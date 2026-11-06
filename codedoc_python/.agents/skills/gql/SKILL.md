---
name: gql
description: >-
  Query a codedoc_python code graph in Cloud Spanner with GQL through Google's Spanner remote MCP
  server (create_session, then execute_sql_readonly), to answer with evidence, before grepping or
  answering from memory: where a function, method, class or module is defined, who calls a function
  or method and what it calls, class hierarchies, a file's or module's dependents and imports, use
  across distributions and repositories, and the impact of a change; and, in its framework layer,
  LangGraph nodes, edges and state keys, FastAPI routes, Cloud Tasks targets, external resources, and
  the function at a stack frame's file and line; and, in its history layer, the commits that changed a
  function or file, their pull requests and the issues those close, the snapshot to read for a deployed
  commit, and past incidents similar to a failure, with their cause and fix. Use it on your own
  initiative whenever a task touches a repository indexed by codedoc_python.
---

# codedoc_python code graph: GQL over the Spanner MCP server

codedoc_python scans a framework-free Python 3 repository, resolves each call, import and base class
with pyright and Python's runtime rules, and writes the result to a property graph in Cloud Spanner:
files, classes, functions and methods, the calls, base classes and imports it could prove, and
candidates for the calls it could not settle. Its framework layer adds the LangGraph graphs, FastAPI
routes, Cloud Tasks targets and external resources that the code writes as literals, and its history
layer the commits of git's first-parent history, the code each one changed and its pull request, the
issues from GitHub, and the incidents that an outside tool records. It
writes an edge only when it can prove the target (zero wrong edges is its hard rule, measured on test
fixtures), so an edge is evidence and a missing edge proves nothing. One graph can hold several
repositories. You query it yourself; no model stands between you and the data.

## When to use it

Before grepping or opening many files of a repository indexed by codedoc_python, and before answering
a question about one from memory. Not for a file already open in front of you. If you cannot reach the
database, say so and read the code instead; do not guess.

## Connect

1. The server is Google's Spanner remote MCP server, `https://spanner.googleapis.com/mcp`. Setup for
   Claude Code, Antigravity, Gemini CLI, Codex, ADK and plain `gcloud`:
   [references/connect.md](references/connect.md).
2. The database is `projects/<project>/instances/<instance>/databases/<database>`. If your own
   instructions name the database and the graph, use those. Otherwise take the values from
   `.env.example` and `README.md`; never open or print `.env`. The defaults are instance
   `codedoc-instance` and database `codedoc-python`; the project is `GOOGLE_CLOUD_PROJECT`, else
   `gcloud config get-value project`, the same project the MCP connection bills. If the defaults find
   no database, ask the user for its path.
3. Call `create_session` once with `database`, keep the returned `name`, and reuse it for every query.
   When a call answers that the session is not found, create a new one.
4. Run each query with `execute_sql_readonly` (`session`, `sql`, `parameters`). Pass every value as a
   parameter: `@fqmn` in the text and
   `{"name": "fqmn", "type": {"code": "STRING"}, "value": "iryo.billing.fee.FeeCalculator.calculate"}`
   in `parameters`. Integers travel as strings, in both directions. The answer's
   `metadata.rowType.fields` names the columns of each row in `rows`; no `rows` means no rows. When the
   graph is not found, list the database's graphs with plain SQL:
   `SELECT PROPERTY_GRAPH_NAME FROM INFORMATION_SCHEMA.PROPERTY_GRAPHS`.
5. Read only. Never call `execute_sql`, `commit`, `update_database_schema`, `create_database`,
   `create_instance` or `update_instance`: the pipeline alone writes the graph.

## What the graph holds

| Part | Comes from | Present |
|---|---|---|
| `Files`, `Classes`, `Methods`, `Directories`, and the structure edges, certain edges and candidates inside each repository | the graph track: tree-sitter, pyright and Python's runtime rules, no LLM (`analyze`, `generate graph`) | after any graph run of the repository |
| `summary` text on `Files`, `Directories` and `Modules`; the `Modules` topics and `FileBelongsToModule` | the wiki track: Gemini, Phases 2 to 6, writing to disk; a graph run loads its output | only after a graph run that found the wiki output (`analyze`, or `generate graph` after `generate wiki`) |
| `CrossRepoCalls`, `CrossRepoRef` | `crossref`, run after the repositories are ingested | only after `crossref` ran |
| The framework layer: `LgGraphs`, `LgNodes`, `LgStateKeys`, `ApiRoutes`, `Resources`, and the edges between them and `Methods` | Phase 1.7 of the graph track: tree-sitter reads the LangGraph builders, FastAPI routes, Cloud Tasks calls and resource names written as literals, no LLM | after any graph run of the repository; no rows when its code uses none of these |
| The history layer: `Commits`, `PullRequests`, and the edges `CommitModifiesFile`, `CommitModifiesClass`, `CommitModifiesMethod` and `CommitInPullRequest` | `history`: git's first-parent history of a checkout, the lines each commit changed, and the pull request number its subject names; with a GitHub token, each pull request's author, state and description from the GitHub API; no LLM | after `history` ran for the repository; `CommitModifies*` only for a commit whose snapshot is complete (`Commits.snapshot`) |
| `Issues` and `PullRequestClosesIssue` | `history` with a GitHub token: the repository's issues from the GitHub API, and the closing keywords (`Fixes #N`) in pull request descriptions and in the messages of their commits | only after `history` ran with `GITHUB_TOKEN` set |
| `Incidents`, and the edges `IncidentCausedBy`, `IncidentFixedBy` and `IncidentInvolves` | an outside tool that records incidents, never the pipeline; it embeds each incident with the model `HistoryEmbedding` | only when such a tool wrote them |

| Table | One row is |
|---|---|
| `Files` | a `.py` file: `path` is repo-relative, `directory` its repo-relative directory (empty at the root), `module` its Python module name |
| `Classes` | a class, plus one `<module>` pseudo-class per file |
| `Methods` | a function, method, lambda or property accessor, plus one `<module>` pseudo-member per file |
| `Directories` | a directory that holds scanned files or lies above one; `name` is its base name only |
| `Modules` | a functional topic that Gemini grouped files into; not a Python module |

| Edges | What they say |
|---|---|
| `FileDefinesClass`, `ClassDefinesMethod`, `DirContainsFile` | structure: a file defines a class, a class holds a member, a directory holds a file directly |
| `MethodCalls`, `ClassInherits`, `FileImports` | certain calls, base classes and executed imports inside one repository |
| `FileDependsOn` | a file reaches another file through its certain calls, base classes or imports |
| `PossiblyCalls` | candidate targets of a call that could not be settled |
| `FileBelongsToModule` | a file that a topic names |
| `CrossRepoCalls`, `CrossRepoRef` | calls, and imports, base classes and constructor calls, into another repository |

- Every node has `repo`. One graph holds several repositories, and the same path or name in two
  repositories is two nodes. Each repository is an island, with two exceptions: `CrossRepoCalls` and
  `CrossRepoRef` cross from one repository to another, and the history layer's `CommitModifies*` and
  `IncidentInvolves` edges go from a base repository's `Commits` and `Incidents` into its snapshots
  (`<repo>@<sha12>`).
- `summary` is prose only on `Files`, `Directories` and `Modules`: Japanese text from the wiki track,
  cut at 4,000 characters, and empty while the graph holds no wiki output for the repository. On
  `Classes` it is the label `<fqcn>: <kind>`, on `Methods` the `fqmn`. The wiki pages themselves stay
  on disk in the pipeline's output directory, not in the graph.
- `Modules` are topics; their names and grain change from run to run. The Python module of a file is
  `Files.module` (also `Classes.module`), and its functions hang on the file's `<module>` pseudo-class.
- `Directories` carry no path. A file's repo-relative directory is `Files.directory`; the directory
  node that holds the file is the source of its `DirContainsFile` edge (cookbook C5).

## How Python code is represented

- Each file has one pseudo-class `<module>` (`Classes.kind = 'module'`, `qualname = '<module>'`). Its
  methods are the module-level functions (`member_kind = 'function'`) and the pseudo-member `<module>`
  (`member_kind = 'module_body'`), which stands for the file's top-level code and is the caller of
  every call made at module level.
- The caller of a call is the code that runs it: a function's body, a lambda's own member, the scope
  around a comprehension. Decorators, default values, base classes and class bodies run when the
  definition runs, so their calls come from the scope around the `def` or `class`.
- Nested functions and lambdas belong to the class (or `<module>`) of their outermost definition.
- Qualified names follow PEP 3155, with three forms added:

| Definition | `qualname` |
|---|---|
| method | `Cls.method` |
| nested class | `Outer.Inner` |
| nested function | `outer.<locals>.inner` |
| lambda | `outer.<locals>.<lambda@L>`, with `L` its line |
| property accessor | `Cls.prop{get}`, `Cls.prop{set}`, `Cls.prop{del}` |
| top-level code | `<module>` |

- `fqcn` and `fqmn` are `<module>.<qualname>`, for example `iryo.billing.fee.FeeCalculator.calculate`.
  `name` repeats across classes and modules: match on `fqcn` and `fqmn`.
- `@overload` declarations fold into the implementation. A qualname defined twice in one file (a
  redefinition, a platform branch) is one node, shown with its last definition.
- `distribution` is the owning unit's PEP 503 name (for example `iryo-billing`), a column of `Files`,
  `Classes` and `Methods`, never part of an ID. One repository can hold several distributions.
- `decorators` and `entry_points` are JSON arrays stored as strings, `[]` when none; `entry_points`
  names the `[project.scripts]` and `[project.gui-scripts]` entries that run the function. `metaclass`
  is empty when none. A function's `start_line` is its `def` line, not a decorator's; a decorated
  class's `start_line` is its first decorator's line.

The schema facts below are rendered from the code by `python -m graph_generator skill`.

<!-- BEGIN schema facts: rendered by `python -m graph_generator skill`; do not edit between the markers -->
- **Graph:** `code_graph_a`, the default of `GRAPH_NAME`; every recipe uses it. If the repository's settings set another `GRAPH_NAME`, use that name instead.
- **Node labels:** `Files`, `Classes`, `Methods`, `Modules`, `Directories`, `LgGraphs`, `LgNodes`, `LgStateKeys`, `ApiRoutes`, `Resources`, `Commits`, `PullRequests`, `Issues`, `Incidents`. Every node has `repo`.
- **Edge labels:** `FileImports` (`Files` → `Files`); `FileDependsOn` (`Files` → `Files`); `ClassInherits` (`Classes` → `Classes`); `MethodCalls` (`Methods` → `Methods`); `PossiblyCalls` (`Methods` → `Methods`); `FileDefinesClass` (`Files` → `Classes`); `ClassDefinesMethod` (`Classes` → `Methods`); `FileBelongsToModule` (`Files` → `Modules`); `DirContainsFile` (`Directories` → `Files`); `CrossRepoRef` (`Classes` → `Classes`); `CrossRepoCalls` (`Methods` → `Methods`); `LgGraphHasNode` (`LgGraphs` → `LgNodes`); `LgEdges` (`LgNodes` → `LgNodes`); `LgNodeRuns` (`LgNodes` → `Methods`); `LgNodeInvokesGraph` (`LgNodes` → `LgGraphs`); `LgNodeReadsKey` (`LgNodes` → `LgStateKeys`); `LgNodeWritesKey` (`LgNodes` → `LgStateKeys`); `RouteHandledBy` (`ApiRoutes` → `Methods`); `MethodEnqueuesTo` (`Methods` → `ApiRoutes`); `MethodUsesResource` (`Methods` → `Resources`); `CommitModifiesFile` (`Commits` → `Files`); `CommitModifiesClass` (`Commits` → `Classes`); `CommitModifiesMethod` (`Commits` → `Methods`); `CommitInPullRequest` (`Commits` → `PullRequests`); `PullRequestClosesIssue` (`PullRequests` → `Issues`); `IncidentCausedBy` (`Incidents` → `Commits`); `IncidentFixedBy` (`Incidents` → `PullRequests`); `IncidentInvolves` (`Incidents` → `Methods`).
- **Readable keys:** `Methods.fqmn`, `Classes.fqcn`, `Files.path`, `Files.module`, `Modules.name`, `LgNodes.path`, `ApiRoutes.path`, `Resources.name`, `Commits.sha`, `PullRequests.number`, `Incidents.incident_key`, each with `repo`. The `*_id` columns are hashes; never ask a person for one.
- **Certain edges:** `MethodCalls`, `ClassInherits`, `FileImports`, `FileDependsOn`. `MethodCalls.resolution` is one of `lsp`, `iface-impl`, `import-table`, `convention:init`, `convention:cls`, `convention:call_object`, `convention:partial`, `convention:alias`, `convention:dunder`, `convention:with`, `convention:property`, `convention:dispatch_literal`, `convention:getattr_literal`, `convention:import_literal`.
- **Candidates:** `PossiblyCalls`, with `reason` (`ambiguous`, `union`, `mixed`, `conditional-binding`, `stdlib-shadow`, `duplicate-package`, `decorated`, `dispatch`, `override`, `cls-dispatch`, `name-heuristic`) and `candidate_count`.
- **Call site kinds** (`MethodCalls.site_kind`, `CrossRepoCalls.site_kind`): `call`, `decorator`, `operator`, `subscript`, `with`, `attribute_get`, `attribute_set`.
- **Framework layer:** `LgGraphs`, `LgNodes`, `LgStateKeys`, `ApiRoutes`, `Resources` and the edges between them and `Methods` come from Phase 1.7 and hold literal facts only: LangGraph graphs, nodes, edges and state keys, FastAPI routes, Cloud Tasks targets and external resource names written as literals. What is not literal is counted, never written. `LgNodes.name` is the LangGraph node name and the Langfuse span name.
- **History layer:** `Commits`, `PullRequests` and the edges `CommitModifiesFile`, `CommitModifiesClass`, `CommitModifiesMethod` and `CommitInPullRequest` are written by `python -m graph_generator history` from git: the first-parent commits and the pull requests their subjects name. With a GitHub token, the GitHub API's pull requests replace those of the same number, and `Issues` and `PullRequestClosesIssue` are added. Their `repo` is the base repository, while the files, classes and methods a commit changed are nodes of a snapshot repository `<repo>@<sha12>`. Only a commit with a complete snapshot (`Commits.snapshot`) has `CommitModifies*` edges. `Incidents` and the edges `IncidentCausedBy`, `IncidentFixedBy` and `IncidentInvolves` are written by an outside tool, never by the pipeline; `IncidentInvolves` goes into a snapshot too.
- **Search:** no full-text index. One model, `HistoryEmbedding`, embeds `PullRequests`, `Issues` and `Incidents`: compare with `COSINE_DISTANCE` in plain SQL, the query text embedded by `ML.PREDICT` (cookbook H7), and never the `embedding` of another table. Otherwise find nodes by a readable key, or by part of a name with `STARTS_WITH`, `ENDS_WITH`, `REGEXP_CONTAINS` or `LIKE`. Never return `embedding`.
- **Every table, property and value:** [references/schema.md](references/schema.md).
<!-- END schema facts -->

A person names a function or method by its dotted name, a class by its `fqcn`, a file by its
repo-relative path. Filter every key on `repo`. `fqmn` and `fqcn` are unique per repository for
package code, but not always: a loose script outside every import root (a test too) takes its file
stem as module name, so two `run.py` scripts in different directories both give `run.main`, and two
units that ship the same module path repeat its names. `path` is unique per repository. When a key
returns several rows, show them all and tell them apart by `Files.path` (joined on `file_id`, cookbook
F1) instead of guessing. Every graph in the database reads the same tables, so rows written under
another `ID_PREFIX` (a side-by-side ingest) appear too; their `*_id` values start with that prefix. If
you do not know the repository's name, list the repositories first (cookbook C1).

## Rules that decide whether an answer is right

- **Certainty.** `MethodCalls`, `ClassInherits`, `FileImports` and `FileDependsOn` hold only targets
  confirmed inside the repository, each with a `resolution` provenance (the schema facts list them).
  `PossiblyCalls` are candidates, with `reason` and `candidate_count`; the candidates of one call site
  are alternatives, not several calls. Rows are kept per caller and candidate, so the candidates of
  two call sites in one caller merge, and `reason` and `candidate_count` are those of the first site.
  Report certain and candidate links apart. A candidate never becomes
  certain by counting. Above `POSSIBLY_CALLS_MAX_CANDIDATES` (default 5) candidates, a call site writes
  no candidate rows at all.
- **Never edged.** Calls into the standard library or third-party packages (`external`), builtins
  (`builtin`) and targets chosen at run time (`dynamic`) are counted by the pipeline, never edged.
- **Constructors.** `C(...)` edges to `C.__init__`, with `convention:init`, only when an in-repo
  `__init__` certainly runs. Otherwise the call has no edge, for example: no in-repo `__init__` in the
  MRO; an outside base anywhere in the MRO that is not a standard one (such as `Enum`, `NamedTuple`,
  `Protocol` or a third-party base), or an outside base met before the `__init__`; a generated
  `__init__` (`@dataclass`); a metaclass `__call__`, an in-repo `__new__` or a class decorator the
  rules do not know.
- **Overrides.** A method call's edge goes to the method that the receiver's static type resolves to.
  A call on an abstract method has an `lsp` edge to it; when the receiver's type has exactly one
  concrete implementation in the repository, an `iface-impl` edge to that implementation comes with
  it, and with two or more, `PossiblyCalls` with reason `override` go to each. A concrete method that a
  subclass overrides gets no such help: a call through the base type has an edge to the base method
  only. Before changing an override, read the callers of the method it overrides too (cookbook C17,
  then C10).
- **Operators and attributes.** Operators, subscripts, `with` blocks and property reads and writes
  become `MethodCalls` too when a rule proves which in-repo special method or accessor runs; a decorator
  is a call made when the definition runs. `site_kind` tells them apart.
- **One row per pair.** Each edge table keeps one row per source and destination (`CrossRepoRef` one
  per `kind` as well, `LgEdges` one per `kind` and `branch`). `call_line` and `site_kind` are those of
  the first call in the caller's file; later calls of the same pair are not rows.
- **Absence.** No row means "not recorded", not "not called": the target is outside the graph, or the
  pipeline could not prove it. Version 1 does not handle descriptors (`__get__`, `__set__`), forwarding
  through `__getattr__` (a module's `__getattr__` too), mixins that reach host methods through
  `super()`, `singledispatch`, unary operators or `del`; calls inside annotations are not call sites.
  Call resolution still does not interpret framework conventions (Django, FastAPI, Flask, SQLAlchemy,
  Celery, pytest fixtures, DI containers): targets named by strings or argument names are `dynamic`,
  calls into the framework `external`. The framework layer records the literal LangGraph, FastAPI,
  Cloud Tasks and resource facts in its own tables (cookbook L1 to L8) and adds no `MethodCalls`; what
  is not literal there is counted, never written. Calls into peer repositories get no convention
  rules (a peer class's constructor records the class, not its `__init__`). Imports under
  `if TYPE_CHECKING:` are not `FileImports` and add no `FileDependsOn`. Say which absence you mean.
- **Distributions and repositories.** Calls between distributions of one repository are ordinary
  `MethodCalls`: compare the `distribution` of both ends. Calls and references between repositories
  are only `CrossRepoCalls` and `CrossRepoRef`, written by `crossref` after the repositories are
  ingested; a repository ingested without its peers has few or none.
- **Evidence.** Cite `path:line`. A definition is `Files.path` with its `start_line`. A certain call
  is the caller's file with `MethodCalls.call_line`, the line of the first call of that caller and
  callee pair; the pair's other calls are in the code but are not rows. `PossiblyCalls`,
  `CrossRepoCalls` and `CrossRepoRef` have no line column: cite the source's file with its
  `start_line` (for a call, the caller's `Methods.start_line`) and say that the line of the site is
  not recorded. `Classes` and `Methods` have no path: join `Files` on `file_id` (cookbook F1) or walk
  `FileDefinesClass` and `ClassDefinesMethod`.
- **Stale rows.** Every write is an upsert: ingesting again updates and adds rows but deletes none, so
  rows of deleted or renamed symbols can remain until the repository is forgotten
  (`python -m graph_generator forget`) and ingested again, or the database is rebuilt, and so can the
  edge of a call that was removed between two functions that still exist; it still looks certain.
  Their nodes stay too, so `python -m graph_generator validate` cannot find them: its orphan check only
  finds an edge whose node is gone. Revision snapshots are the exception: a repository named
  `<repo>@<sha12>` (the first 12 hex digits of a commit SHA) was written once from that commit by
  `--revision` and is never updated in place, so it holds no stale rows; rebuilding one starts with
  `forget`. When a row and the file disagree, trust the file and say so; for a snapshot, that is the
  file at its commit, not the working tree.

## Writing GQL that Spanner accepts

- Start every graph query with `GRAPH` and the graph name, then `MATCH`, and end with `RETURN`.
- Label every node and edge (`(m:Methods)`, `-[e:MethodCalls]->`) and draw each edge in its declared
  direction, from source to destination as the schema facts show. An unlabeled edge (`-[e]-`) is for
  exploring around one known node only (cookbook F3).
- Return properties, never a bare node or edge, and never `embedding`.
- Give every RETURN column its own name. Spanner rejects two columns with one name, so alias repeated
  properties (`caller.fqmn AS caller_fqmn, callee.fqmn AS callee_fqmn`).
- There is no full-text index: find part of a name with `REGEXP_CONTAINS` or
  `STRPOS(LOWER(x), LOWER(@part)) > 0` (cookbook F2, F4).
- Similarity is plain SQL, not GQL: embed the text with `ML.PREDICT(MODEL HistoryEmbedding, ...)` and
  the task type `RETRIEVAL_QUERY`, then order `PullRequests`, `Issues` or `Incidents` by
  `COSINE_DISTANCE` to that vector (cookbook H7).
- Never use a reserved word (`order`, `group`, `table`, `inner`, `left`, `right`, `end`, `from`, ...)
  as a variable or an alias.
- No `HAVING` in GQL. End the aggregating `RETURN` with `NEXT` and continue with
  `FILTER cnt > 1 RETURN ...` (cookbook C21), or wrap the graph query in SQL with `GRAPH_TABLE` and use
  `GROUP BY ... HAVING` there.
- A quantified path takes one edge label: `-[:MethodCalls]->{1,3}`. A quantified edge variable is a
  group; read no property from it. Each hop multiplies the rows, so keep the bounds small.
- Filter on `repo` whenever the graph holds more than one repository.
- Do not rely on the server to cap results: count first (`COUNT(*)`), then list with `ORDER BY` and
  `LIMIT`. A result over 10 MiB fails.

## Recipes

[references/cookbook.md](references/cookbook.md) holds queries by job, each linted against the schema:
find (by key, by part of a name, around a node, by words in summaries, by a stack frame's file and
line), understand, calls, hierarchy, dependencies, verify, the framework layer, and the history layer.
A usual path: the repository (C1), the node (F1 or F2), then the recipe for the question. From a stack
frame: F5 gives the function, L6 the LangGraph node that runs it. From a deployed commit: H1 gives the
snapshot to read as `@repo`, H2 the functions the commit changed. From an error: H7 gives similar past
incidents with their fix, H8 an incident's cause and fix, H9 the incidents that involved a function.
Start from the closest recipe and change only what you must.

## Answer

Answer in the user's language. State results as facts with `path:line`, give the certainty of each
link (a certain edge with its `resolution`, or a candidate with its `reason`), and say what is not
recorded and why: a target outside the graph, a call the pipeline could not settle, a version 1 limit,
or wiki output or `crossref` rows that the graph does not hold yet. Never guess.
