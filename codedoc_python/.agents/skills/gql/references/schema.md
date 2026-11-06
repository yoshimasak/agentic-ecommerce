# The code graph schema

<!-- Generated from the schema by `python -m graph_generator skill`. Do not edit. -->

14 node tables and 28 edge tables in the property graph (default name `code_graph_a`). Every table is a label of the same name, and its columns are the label's properties. The `*_id` columns are hashes: match nodes on their readable keys (`Methods.fqmn`, `Classes.fqcn`, `Files.path`, `Files.module`, `Modules.name`, `LgNodes.path`, `ApiRoutes.path`, `Resources.name`, `Commits.sha`, `PullRequests.number`, `Incidents.incident_key`). An edge's ends are fixed by its table; draw it from source to destination as shown.

## Node tables

### `Files`

One `.py` file of a scanned repository. Key: `file_id`.

| Property | Type | Meaning |
|---|---|---|
| `file_id` | `STRING` | ID of the file (a hash). |
| `file_name` | `STRING` | Base name. |
| `extension` | `STRING` | Always `.py`. |
| `directory` | `STRING` | Repository-relative directory; empty for the root. |
| `path` | `STRING` | Repository-relative path. Readable key, unique per repository. |
| `origin` | `STRING` | Where the file sits in its unit. Values: `package`, `script`, `test`. |
| `module` | `STRING` | Dotted Python module name; a loose script's is its file stem. |
| `distribution` | `STRING` | The owning unit's PEP 503 name (for example `iryo-billing`); empty when the file belongs to no unit. |
| `summary` | `STRING` | Japanese summary written by the wiki track (Phase 2); empty when only the graph track ran. |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Vector written by Phase 10 for the pipeline's own use. Never return it. |

Edges out: `FileImports` → `Files`, `FileDependsOn` → `Files`, `FileDefinesClass` → `Classes`, `FileBelongsToModule` → `Modules`.

Edges in: `FileImports` ← `Files`, `FileDependsOn` ← `Files`, `DirContainsFile` ← `Directories`, `CommitModifiesFile` ← `Commits`.

### `Classes`

One class. Every file also has one `<module>` pseudo-class (`kind = 'module'`) whose methods are the file's module-level functions. Key: `class_id`.

| Property | Type | Meaning |
|---|---|---|
| `class_id` | `STRING` | ID of the class (a hash). |
| `name` | `STRING` | Simple name; repeats across modules. |
| `qualname` | `STRING` | PEP 3155 qualified name inside the module (`Outer.Inner`); `<module>` for the pseudo-class. |
| `module` | `STRING` | Dotted Python module name of the defining file. |
| `fqcn` | `STRING` | `<module>.<qualname>`. Readable key. |
| `file_id` | `STRING` | The defining file (`Files.file_id`). |
| `kind` | `STRING` | Values: `class`, `protocol`, `abc`, `dataclass`, `enum`, `namedtuple`, `typeddict`, `exception`, `module`. |
| `decorators` | `STRING` | Decorators as a JSON array in a string; `[]` when none. |
| `metaclass` | `STRING` | Metaclass expression; empty when none. |
| `start_line` | `INT64` | First line (1-based): the `def` line of a function; a decorated class starts at its first decorator. |
| `end_line` | `INT64` | Last line (1-based). |
| `origin` | `STRING` | Where the file sits in its unit. Values: `package`, `script`, `test`. |
| `distribution` | `STRING` | The owning unit's PEP 503 name (for example `iryo-billing`); empty when the file belongs to no unit. |
| `summary` | `STRING` | `<fqcn>: <kind>`, not a prose summary. |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Vector written by Phase 10 for the pipeline's own use. Never return it. |

Edges out: `ClassInherits` → `Classes`, `ClassDefinesMethod` → `Methods`, `CrossRepoRef` → `Classes`.

Edges in: `ClassInherits` ← `Classes`, `FileDefinesClass` ← `Files`, `CrossRepoRef` ← `Classes`, `CommitModifiesClass` ← `Commits`.

### `Methods`

One function, method, lambda or property accessor. Every file also has one `<module>` pseudo-member (`member_kind = 'module_body'`) for its top-level code. Key: `method_id`.

| Property | Type | Meaning |
|---|---|---|
| `method_id` | `STRING` | ID of the method (a hash). |
| `name` | `STRING` | Simple name; repeats across classes and modules. |
| `class_id` | `STRING` | The owning class (`Classes.class_id`); the `<module>` pseudo-class for module-level functions and top-level code. |
| `file_id` | `STRING` | The defining file (`Files.file_id`). |
| `qualname` | `STRING` | PEP 3155 qualified name inside the module: `Cls.method`, `outer.<locals>.inner`, `outer.<locals>.<lambda@L>` (L its line), `Cls.prop{get}` / `{set}` / `{del}`, `<module>` for top-level code. |
| `fqmn` | `STRING` | `<module>.<qualname>`. Readable key. |
| `signature` | `STRING` | Display form built from the parameters, `def name(a: T = ...) -> R` with every default shown as `...`; `<module>` for top-level code. |
| `member_kind` | `STRING` | Values: `function`, `method`, `classmethod`, `staticmethod`, `property_get`, `property_set`, `property_del`, `lambda`, `module_body`. |
| `decorators` | `STRING` | Decorators as a JSON array in a string; `[]` when none. |
| `return_type` | `STRING` | Return annotation as written; empty when none. |
| `start_line` | `INT64` | First line (1-based): the `def` line of a function; a decorated class starts at its first decorator. |
| `end_line` | `INT64` | Last line (1-based). |
| `origin` | `STRING` | Where the file sits in its unit. Values: `package`, `script`, `test`. |
| `distribution` | `STRING` | The owning unit's PEP 503 name (for example `iryo-billing`); empty when the file belongs to no unit. |
| `entry_points` | `STRING` | `[project.scripts]` / `[project.gui-scripts]` names that run it, as a JSON array in a string; `[]` when none. |
| `summary` | `STRING` | The `fqmn` again, not a prose summary. |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: `MethodCalls` → `Methods`, `PossiblyCalls` → `Methods`, `CrossRepoCalls` → `Methods`, `MethodEnqueuesTo` → `ApiRoutes`, `MethodUsesResource` → `Resources`.

Edges in: `MethodCalls` ← `Methods`, `PossiblyCalls` ← `Methods`, `ClassDefinesMethod` ← `Classes`, `CrossRepoCalls` ← `Methods`, `LgNodeRuns` ← `LgNodes`, `RouteHandledBy` ← `ApiRoutes`, `CommitModifiesMethod` ← `Commits`, `IncidentInvolves` ← `Incidents`.

### `Modules`

One functional topic that Gemini grouped files into (Phase 4). Not a Python module: the module name is `Files.module`. Key: `module_id`.

| Property | Type | Meaning |
|---|---|---|
| `module_id` | `STRING` | ID of the topic (a hash). |
| `name` | `STRING` | Topic name (Japanese). Readable key. |
| `summary` | `STRING` | Japanese topic summary written by the wiki track (Phase 5). |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Vector written by Phase 10 for the pipeline's own use. Never return it. |

Edges out: (none).

Edges in: `FileBelongsToModule` ← `Files`.

### `Directories`

One directory of a scanned repository. Key: `dir_id`.

| Property | Type | Meaning |
|---|---|---|
| `dir_id` | `STRING` | ID of the directory (a hash). |
| `name` | `STRING` | Base name of the directory only; repeats. A file's directory path is `Files.directory`. |
| `summary` | `STRING` | Japanese directory summary written by the wiki track (Phase 3). |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: `DirContainsFile` → `Files`.

Edges in: (none).

### `LgGraphs`

One LangGraph `StateGraph` built in the code: a name assigned once from `StateGraph(...)`, with its `add_node`, `add_edge` and similar calls. Framework layer (Phase 1.7), like the tables below. Key: `graph_id`.

| Property | Type | Meaning |
|---|---|---|
| `graph_id` | `STRING` | ID of the graph (a hash). |
| `name` | `STRING` | `compile(name=...)` when literal, else the holder's qualname; for a graph built at module level, the variable. |
| `holder` | `STRING` | Qualname of the member that builds the graph (`<module>` at module level). |
| `state_schema` | `STRING` | The state schema argument of `StateGraph(...)` as written. |
| `file_id` | `STRING` | The file that builds the graph (`Files.file_id`). |
| `line` | `INT64` | Line of the `StateGraph(...)` call. |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: `LgGraphHasNode` → `LgNodes`.

Edges in: `LgNodeInvokesGraph` ← `LgNodes`.

### `LgNodes`

One node of a graph, including its `__start__` and `__end__` pseudo nodes when an edge names them. `name` is the LangGraph node name, which is also the Langfuse span name of the node. Key: `lg_node_id`.

| Property | Type | Meaning |
|---|---|---|
| `lg_node_id` | `STRING` | ID of the node (a hash). |
| `name` | `STRING` | The LangGraph node name, which is also the Langfuse span name of the node; `__start__` and `__end__` for the pseudo nodes. |
| `path` | `STRING` | The node's name prefixed with the path of the node that runs its graph (`brain/retrieve`); the bare name when no node, or more than one, runs the graph. Readable key. |
| `kind` | `STRING` | Values: `function`, `subgraph`, `start`, `end`. |
| `graph_id` | `STRING` | The graph that holds the node (`LgGraphs.graph_id`). |
| `file_id` | `STRING` | The file that builds the node's graph (`Files.file_id`). |
| `line` | `INT64` | Line of the call that declares the node; for a pseudo node, of the first edge call that names it. |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: `LgEdges` → `LgNodes`, `LgNodeRuns` → `Methods`, `LgNodeInvokesGraph` → `LgGraphs`, `LgNodeReadsKey` → `LgStateKeys`, `LgNodeWritesKey` → `LgStateKeys`.

Edges in: `LgGraphHasNode` ← `LgGraphs`, `LgEdges` ← `LgNodes`.

### `LgStateKeys`

One key of a state schema class: an annotated assignment in its body or in an in-repo base class. Key: `state_key_id`.

| Property | Type | Meaning |
|---|---|---|
| `state_key_id` | `STRING` | ID of the key (a hash). |
| `name` | `STRING` | The key as written in the schema class. |
| `schema_class` | `STRING` | `fqcn` of the graph's state schema class; an inherited key is listed under that class too. |
| `type` | `STRING` | The annotation as written. |
| `reducer` | `STRING` | The second argument of `Annotated[...]` (`operator.add`); empty when none. |
| `file_id` | `STRING` | The file of the schema class (`Files.file_id`). |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: (none).

Edges in: `LgNodeReadsKey` ← `LgNodes`, `LgNodeWritesKey` ← `LgNodes`.

### `ApiRoutes`

One FastAPI route on a literal path: a decorator such as `@app.post(path)`, `api_route`, `websocket` or `add_api_route`, with a same-file `include_router` prefix. Key: `route_id`.

| Property | Type | Meaning |
|---|---|---|
| `route_id` | `STRING` | ID of the route (a hash). |
| `method` | `STRING` | Values: `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `HEAD`, `TRACE`, `WEBSOCKET`. |
| `path` | `STRING` | Full path, with the router's prefix and a same-file `include_router` prefix in front. Readable key, with `method`. |
| `app` | `STRING` | `<scope>.<variable>` of the `FastAPI(...)` or `APIRouter(...)` that declares the route (`create_app.app`). |
| `file_id` | `STRING` | The file that registers the route (`Files.file_id`). |
| `line` | `INT64` | Line of the registration: the decorator or the `add_api_route` call. |
| `distribution` | `STRING` | The owning unit's PEP 503 name (for example `iryo-billing`); empty when the file belongs to no unit. |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: `RouteHandledBy` → `Methods`.

Edges in: `MethodEnqueuesTo` ← `Methods`.

### `Resources`

One external resource named by a literal in the code: a Firestore collection, a Langfuse prompt, an Agent Search resource, a Cloud Tasks queue or an environment variable. Key: `resource_id`.

| Property | Type | Meaning |
|---|---|---|
| `resource_id` | `STRING` | ID of the resource (a hash). |
| `kind` | `STRING` | Values: `firestore_collection`, `firestore_collection_group`, `langfuse_prompt`, `search_serving_config`, `search_engine`, `search_data_store`, `tasks_queue`, `env_var`. |
| `name` | `STRING` | The resource name, `*` for each part that is not literal (`conversations/*/messages`). Readable key, with `kind`. |
| `repo` | `STRING` | Repository name. One graph holds several repositories; filter on it when names can repeat. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: (none).

Edges in: `MethodUsesResource` ← `Methods`.

### `Commits`

One commit on the first-parent history of a git checkout, written by `history`. History layer, like the tables below: `repo` is the base repository, while the code a commit changed is in its snapshot repository `<repo>@<sha12>`. Key: `commit_id`.

| Property | Type | Meaning |
|---|---|---|
| `commit_id` | `STRING` | ID of the commit (a hash). |
| `sha` | `STRING` | Full 40-character commit SHA. Readable key; `STARTS_WITH(sha, @sha)` also takes a 12-character prefix. |
| `short_sha` | `STRING` | The first 12 characters of `sha`. |
| `parent_sha` | `STRING` | SHA of the first parent; empty for the root commit. |
| `position` | `INT64` | Depth on the first-parent chain: 1 for the root commit, the parent's plus 1 otherwise. Compare positions within one repository only. |
| `author` | `STRING` | Author name, without the e-mail address. |
| `committed_at` | `STRING` | Commit time in UTC, `YYYY-MM-DDTHH:MM:SSZ`. |
| `subject` | `STRING` | The message's subject line. |
| `message` | `STRING` | The whole message, cut at 4,000 characters. |
| `files` | `STRING` | Every path the commit changed, as a JSON array in a string: files of any kind, also those without a `CommitModifiesFile` row. |
| `pr_number` | `INT64` | Number of the pull request the subject names; 0 when none. |
| `snapshot` | `STRING` | The commit's complete snapshot repository (`<repo>@<sha12>`), set by `history --indexed`; empty while the commit has none. Only a commit with a snapshot has `CommitModifies*` rows. |
| `repo` | `STRING` | The base repository name, never a snapshot's `<repo>@<sha12>`. |
| `embedding` | `ARRAY<FLOAT64>` | Never written (Phase 10 embeds Files, Classes and Modules; the model `HistoryEmbedding` embeds PullRequests, Issues and Incidents). Never return it. |

Edges out: `CommitModifiesFile` → `Files`, `CommitModifiesClass` → `Classes`, `CommitModifiesMethod` → `Methods`, `CommitInPullRequest` → `PullRequests`.

Edges in: `IncidentCausedBy` ← `Incidents`.

### `PullRequests`

One pull request that a commit subject names: `Merge pull request #N from ...` (a merge commit) or a trailing `(#N)` (a squash commit). When `history` ran with a GitHub token, every pull request the GitHub API lists, replacing the one read from git. Key: `pr_id`.

| Property | Type | Meaning |
|---|---|---|
| `pr_id` | `STRING` | ID of the pull request (a hash). |
| `number` | `INT64` | Pull request number. Readable key. |
| `title` | `STRING` | Title. From git: the first line after the subject of a merge commit, or a squash commit's subject without ` (#N)`. |
| `state` | `STRING` | Values: `open`, `closed`, `merged`. |
| `author` | `STRING` | Author's login; empty when read from git. |
| `merged_at` | `STRING` | Merge time in UTC, `YYYY-MM-DDTHH:MM:SSZ`; from git, the commit's time; empty when not merged. |
| `merge_sha` | `STRING` | SHA of the commit that merged it: the merge commit, the squashed commit, or the commit a rebase moved the branch to; empty when not merged. |
| `url` | `STRING` | `https://github.com/<owner>/<name>/pull/<number>` when the repository is on GitHub (its `origin` remote, or `history --github`); empty otherwise. |
| `body` | `STRING` | Description, cut at 4,000 characters; empty when read from git. |
| `source` | `STRING` | Values: `git`, `github`. |
| `repo` | `STRING` | The base repository name. |
| `embedding` | `ARRAY<FLOAT64>` | Vector of the title and the body, written by `history` with the Spanner model `HistoryEmbedding`: compare it with `COSINE_DISTANCE` (cookbook H7). Never return it. |

Edges out: `PullRequestClosesIssue` → `Issues`.

Edges in: `CommitInPullRequest` ← `Commits`, `IncidentFixedBy` ← `Incidents`.

### `Issues`

One issue of the repository on GitHub, read from the GitHub API by `history` when it ran with a GitHub token. Pull requests are not in this table. Key: `issue_id`.

| Property | Type | Meaning |
|---|---|---|
| `issue_id` | `STRING` | ID of the issue (a hash). |
| `number` | `INT64` | Issue number; issues and pull requests share one sequence of numbers. |
| `title` | `STRING` | Title. |
| `state` | `STRING` | `open` or `closed`, as GitHub reports it. |
| `labels` | `STRING` | Label names as a JSON array in a string; `[]` when none. |
| `created_at` | `STRING` | Creation time in UTC, `YYYY-MM-DDTHH:MM:SSZ`. |
| `closed_at` | `STRING` | Closing time in UTC, `YYYY-MM-DDTHH:MM:SSZ`; empty while open. |
| `url` | `STRING` | `https://github.com/<owner>/<name>/issues/<number>`. |
| `body` | `STRING` | Description, cut at 4,000 characters. |
| `repo` | `STRING` | The base repository name. |
| `embedding` | `ARRAY<FLOAT64>` | Vector of the title and the body, written by `history` with the Spanner model `HistoryEmbedding`: compare it with `COSINE_DISTANCE` (cookbook H7). Never return it. |

Edges out: (none).

Edges in: `PullRequestClosesIssue` ← `PullRequests`.

### `Incidents`

One incident: a failure that someone investigated, with its cause and fix. Written by an outside tool, never by the pipeline; `repo` is the base repository. Key: `incident_id`.

| Property | Type | Meaning |
|---|---|---|
| `incident_id` | `STRING` | ID of the incident (a hash). |
| `incident_key` | `STRING` | The writer's own key for the incident, unique per base repository. Readable key. |
| `title` | `STRING` | Title. |
| `summary` | `STRING` | What happened, in the writer's words. |
| `root_cause` | `STRING` | The cause found. |
| `status` | `STRING` | Values: `open`, `resolved`. |
| `started_at` | `STRING` | Start time in UTC, `YYYY-MM-DDTHH:MM:SSZ`. |
| `resolved_at` | `STRING` | Resolution time in UTC, `YYYY-MM-DDTHH:MM:SSZ`; empty while open. |
| `issue_number` | `INT64` | Number of the GitHub issue that tracks the incident; 0 when none. |
| `issue_url` | `STRING` | URL of that issue; empty when none. |
| `revision` | `STRING` | The deployed revision that failed, as the platform names it; empty when unknown. |
| `sha` | `STRING` | Full 40-character SHA of the failing commit: cookbook H1 gives the snapshot to read for it. |
| `lg_node` | `STRING` | `LgNodes.path` of the LangGraph node where the failure showed, such as `brain/retrieve`; empty when none. |
| `error_signature` | `STRING` | A short form of the error, such as the exception type and message. |
| `repo` | `STRING` | The base repository name, never a snapshot's `<repo>@<sha12>`. |
| `embedding` | `ARRAY<FLOAT64>` | Vector of the title, summary, root cause and error signature, written by the incident's writer with the Spanner model `HistoryEmbedding`: compare it with `COSINE_DISTANCE` (cookbook H7). Never return it. |

Edges out: `IncidentCausedBy` → `Commits`, `IncidentFixedBy` → `PullRequests`, `IncidentInvolves` → `Methods`.

Edges in: (none).

## Edge tables

### `FileImports`: `Files` → `Files`

An executed import whose target is a file of the same repository. Imports under `if TYPE_CHECKING:` are left out.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `source_file` | `STRING` | Source end: the importing file. |
| `target` | `STRING` | Destination end: the imported file. |
| `import` | `STRING` | The imported module name. |
| `resolution` | `STRING` | Provenance of the resolved import; values as in `MethodCalls.resolution`. |

### `FileDependsOn`: `Files` → `Files`

The source file reaches the target file through a certain import, call or base class (`FileImports`, `MethodCalls`, `ClassInherits`); never itself.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `source_file` | `STRING` | Source end: the dependent file. |
| `target_file` | `STRING` | Destination end: the file depended on. |
| `resolution` | `STRING` | Always `resolved`. |

### `ClassInherits`: `Classes` → `Classes`

A base class confirmed inside the same repository.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `child_class` | `STRING` | Source end: the subclass. |
| `parent_class` | `STRING` | Destination end: the base class. |
| `kind` | `STRING` | Values: `extends`. |
| `resolution` | `STRING` | Provenance of the resolved base; values as in `MethodCalls.resolution`. |

### `MethodCalls`: `Methods` → `Methods`

A confirmed call into a function or method of the same repository.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `caller_method` | `STRING` | Source end: the code that runs the call site. |
| `callee_method` | `STRING` | Destination end: the function or method called. |
| `callee_name` | `STRING` | The name written at the call site. |
| `resolution` | `STRING` | Values: `lsp`, `iface-impl`, `import-table`, `convention:init`, `convention:cls`, `convention:call_object`, `convention:partial`, `convention:alias`, `convention:dunder`, `convention:with`, `convention:property`, `convention:dispatch_literal`, `convention:getattr_literal`, `convention:import_literal`. |
| `site_kind` | `STRING` | Values: `call`, `decorator`, `operator`, `subscript`, `with`, `attribute_get`, `attribute_set`. |
| `call_line` | `INT64` | Line of the call site in the caller's file. |

### `PossiblyCalls`: `Methods` → `Methods`

A candidate target of a call that could not be confirmed. A call site with more candidates than `POSSIBLY_CALLS_MAX_CANDIDATES` writes no rows.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `caller_method` | `STRING` | Source end: the code that runs the call site. |
| `callee_method` | `STRING` | Destination end: one candidate. |
| `callee_name` | `STRING` | The name written at the call site. |
| `reason` | `STRING` | Values: `ambiguous`, `union`, `mixed`, `conditional-binding`, `stdlib-shadow`, `duplicate-package`, `decorated`, `dispatch`, `override`, `cls-dispatch`, `name-heuristic`. |
| `candidate_count` | `INT64` | How many candidates the call site has. |

### `FileDefinesClass`: `Files` → `Classes`

A file defines a class (its `<module>` pseudo-class included).

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `file_id` | `STRING` | Source end: the file. |
| `class_id` | `STRING` | Destination end: the class. |

### `ClassDefinesMethod`: `Classes` → `Methods`

A class defines a member (module-level functions belong to the file's `<module>` pseudo-class).

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `class_id` | `STRING` | Source end: the class. |
| `method_id` | `STRING` | Destination end: the member. |

### `FileBelongsToModule`: `Files` → `Modules`

A file belongs to a functional topic.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `file_id` | `STRING` | Source end: the file. |
| `module_id` | `STRING` | Destination end: the topic. |

### `DirContainsFile`: `Directories` → `Files`

A directory holds a file directly.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `dir_id` | `STRING` | Source end: the directory. |
| `file_id` | `STRING` | Destination end: the file. |

### `CrossRepoRef`: `Classes` → `Classes`

A class of another repository that the source imports, extends or constructs. Written by `crossref`.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `source_class` | `STRING` | Source end: the importing file's `<module>` pseudo-class (`import`), the subclass (`extends`) or the class whose code constructs (`new`). |
| `target_class` | `STRING` | Destination end: the class (or `<module>` pseudo-class of the module) in the other repository. |
| `source_repo` | `STRING` | Repository of the source end. |
| `target_repo` | `STRING` | Repository of the destination end. |
| `symbol` | `STRING` | Full name of the target: the module, or `<module>.<qualname>`. |
| `kind` | `STRING` | Values: `import`, `extends`, `new`. |

### `CrossRepoCalls`: `Methods` → `Methods`

A call into a function or method of another repository. Written by `crossref`.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `caller_method` | `STRING` | Source end: the code that runs the call site. |
| `callee_method` | `STRING` | Destination end: the function or method of the other repository. |
| `source_repo` | `STRING` | Repository of the caller. |
| `target_repo` | `STRING` | Repository of the callee. |
| `symbol` | `STRING` | Full name of the callee: `<module>.<qualname>`. |
| `site_kind` | `STRING` | Values: `call`, `decorator`, `operator`, `subscript`, `with`, `attribute_get`, `attribute_set`. |

### `LgGraphHasNode`: `LgGraphs` → `LgNodes`

A graph holds a node.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `graph_id` | `STRING` | Source end: the graph. |
| `lg_node_id` | `STRING` | Destination end: the node. |

### `LgEdges`: `LgNodes` → `LgNodes`

A static or conditional edge between two nodes of one graph. A pair has one row per `kind` and `branch`.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `source_node` | `STRING` | Source end: the node the edge leaves. |
| `target_node` | `STRING` | Destination end: the node the edge enters. |
| `kind` | `STRING` | Values: `static`, `conditional`. |
| `branch` | `STRING` | Empty for a static edge. For a conditional edge, the `path_map` key as written; without a `path_map`, the router's return value, the target's name. |
| `router` | `STRING` | `fqmn` of the router function of a conditional edge; empty for a static edge or a router that did not resolve. |
| `line` | `INT64` | Line of the call that adds the edge. |

### `LgNodeRuns`: `LgNodes` → `Methods`

A node runs a function: its action, or the router of a conditional edge that leaves it.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `lg_node_id` | `STRING` | Source end: the node. |
| `method_id` | `STRING` | Destination end: the function or method it runs. |
| `role` | `STRING` | Values: `action`, `router`. |

### `LgNodeInvokesGraph`: `LgNodes` → `LgGraphs`

A node runs another graph: a subgraph node, or a function node whose own body calls `invoke`, `stream` or `batch` (or an async form) on a compiled graph.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `lg_node_id` | `STRING` | Source end: the node. |
| `graph_id` | `STRING` | Destination end: the graph it runs. |

### `LgNodeReadsKey`: `LgNodes` → `LgStateKeys`

A node's function reads a state key: `state["k"]` or `state.get("k")` in its own body.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `lg_node_id` | `STRING` | Source end: the node. |
| `state_key_id` | `STRING` | Destination end: the state key. |
| `line` | `INT64` | Line of the first read. |

### `LgNodeWritesKey`: `LgNodes` → `LgStateKeys`

A node's function writes a state key: a literal key of a dict it returns.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `lg_node_id` | `STRING` | Source end: the node. |
| `state_key_id` | `STRING` | Destination end: the state key. |
| `line` | `INT64` | Line of the first write found: the key in a returned dict, or a `name["k"] = ...` assignment to the returned dict. |

### `RouteHandledBy`: `ApiRoutes` → `Methods`

A route runs its handler function.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `route_id` | `STRING` | Source end: the route. |
| `method_id` | `STRING` | Destination end: the handler. |

### `MethodEnqueuesTo`: `Methods` → `ApiRoutes`

Code that creates a Cloud Tasks task whose literal method and URL path match exactly one route of the repository.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `method_id` | `STRING` | Source end: the code that calls `create_task`. |
| `route_id` | `STRING` | Destination end: the one route with the task's method and path. |
| `http_method` | `STRING` | The task's HTTP method (`POST` when the code gives none). |
| `url_path` | `STRING` | The path of the task's URL, without the query string. |
| `queue` | `STRING` | The literal queue id of `queue_path(...)` in the method or in its class's `__init__`; empty when not literal. |
| `call_line` | `INT64` | Line of the method's first `create_task` call. |

### `MethodUsesResource`: `Methods` → `Resources`

Code that names an external resource.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `method_id` | `STRING` | Source end: the code that names the resource. |
| `resource_id` | `STRING` | Destination end: the resource. |
| `api` | `STRING` | Values: `collection`, `document`, `collection_group`, `get_prompt`, `create_prompt`, `literal`, `serving_config_path`, `data_store_path`, `queue_path`, `environ`, `environ.get`, `getenv`. |
| `call_line` | `INT64` | Line of the first use in that code. |

### `CommitModifiesFile`: `Commits` → `Files`

A commit changed a file of its snapshot, or deleted a file of its parent's snapshot. Only a commit with a complete snapshot (`Commits.snapshot`) has `CommitModifies*` rows.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `commit_id` | `STRING` | Source end: the commit. |
| `file_id` | `STRING` | Destination end: the file. |
| `lines_added` | `INT64` | Lines the commit added to the target. |
| `lines_deleted` | `INT64` | Lines the commit deleted from the target. |

### `CommitModifiesClass`: `Commits` → `Classes`

A commit changed lines of a class body outside every method of the class.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `commit_id` | `STRING` | Source end: the commit. |
| `class_id` | `STRING` | Destination end: the class. |
| `change` | `STRING` | Values: `added`, `modified`, `deleted`. |
| `lines_added` | `INT64` | Lines the commit added to the target. |
| `lines_deleted` | `INT64` | Lines the commit deleted from the target. |

### `CommitModifiesMethod`: `Commits` → `Methods`

A commit changed lines of a function or method (the innermost one that holds each line), or of the file's `<module>` member for a line outside every function and class. Code the commit deleted is a node of the parent's snapshot (`change = 'deleted'`).

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `commit_id` | `STRING` | Source end: the commit. |
| `method_id` | `STRING` | Destination end: the function, method or `<module>` member. |
| `change` | `STRING` | Values: `added`, `modified`, `deleted`. |
| `lines_added` | `INT64` | Lines the commit added to the target. |
| `lines_deleted` | `INT64` | Lines the commit deleted from the target. |

### `CommitInPullRequest`: `Commits` → `PullRequests`

A commit whose subject names the pull request, or the commit that the GitHub API names as a merged pull request's `merge_sha` (a rebase merge names no number).

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `commit_id` | `STRING` | Source end: the commit. |
| `pr_id` | `STRING` | Destination end: the pull request. |

### `PullRequestClosesIssue`: `PullRequests` → `Issues`

A pull request names the issue with a closing keyword (`Fixes #N`, `closes: #N`, ...) in its description or in the message of a commit linked to it. Written only with the GitHub API, and only to an issue the API listed.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `pr_id` | `STRING` | Source end: the pull request. |
| `issue_id` | `STRING` | Destination end: the issue. |

### `IncidentCausedBy`: `Incidents` → `Commits`

The commit that the incident's writer holds responsible.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `incident_id` | `STRING` | Source end: the incident. |
| `commit_id` | `STRING` | Destination end: the commit held responsible. |
| `confidence` | `INT64` | How sure the writer is, from 0 to 100. |

### `IncidentFixedBy`: `Incidents` → `PullRequests`

The pull request that fixed the incident.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `incident_id` | `STRING` | Source end: the incident. |
| `pr_id` | `STRING` | Destination end: the pull request. |

### `IncidentInvolves`: `Incidents` → `Methods`

A function or method that the incident involved, as its cause or as a symptom: a node of a snapshot repository `<repo>@<sha12>`, so the edge goes from the base repository into a snapshot.

| Property | Type | Meaning |
|---|---|---|
| `edge_id` | `STRING` | ID of the edge (a hash). |
| `incident_id` | `STRING` | Source end: the incident. |
| `method_id` | `STRING` | Destination end: the function or method, a node of a snapshot repository. |
| `role` | `STRING` | Values: `cause`, `symptom`. |

## Values

Every value an enumerated property takes, with its meaning.

### `Methods.member_kind`

- `function`: a `def` outside a class body: a module-level function or one nested in another function
- `method`: a `def` in a class body that is none of the kinds below
- `classmethod`: a method decorated with `@classmethod`
- `staticmethod`: a method decorated with `@staticmethod`
- `property_get`: a property getter (`@property`), qualname `Cls.prop{get}`
- `property_set`: a property setter (`@prop.setter`), qualname `Cls.prop{set}`
- `property_del`: a property deleter (`@prop.deleter`), qualname `Cls.prop{del}`
- `lambda`: a lambda, qualname `outer.<locals>.<lambda@L>` with L its line
- `module_body`: the file's top-level code, qualname `<module>`: the caller of every call made at module level

### `Classes.kind`

- `class`: an ordinary class
- `protocol`: a `typing.Protocol` subclass
- `abc`: an `ABC` subclass or a class with `metaclass=ABCMeta`
- `dataclass`: a class decorated with `@dataclass`
- `enum`: an `Enum` family subclass (`Enum`, `IntEnum`, `StrEnum`, `Flag`, `IntFlag`)
- `namedtuple`: a `NamedTuple` subclass
- `typeddict`: a `TypedDict` subclass
- `exception`: a class whose name or a base's name ends in `Error` or `Exception`
- `module`: the file's `<module>` pseudo-class

### `origin` (Files, Classes, Methods)

- `package`: a file inside an import root of its unit
- `script`: a file outside every import root (its module name is the file stem)
- `test`: a file under a `tests` or `test` directory, `test_*.py`, `*_test.py` or `conftest.py`

### `MethodCalls.resolution`

- `lsp`: pyright's definition location, checked by the rules and gates
- `iface-impl`: the one implementation of an abstract method; always comes with the `lsp` edge to the abstract method itself
- `import-table`: import statements alone, used when pyright could not run for the file
- `convention:init`: `C(...)` runs a certain in-repo `__init__` of the class C
- `convention:cls`: `cls(...)` or `type(self)(...)` runs one `__init__` for the class and every subclass
- `convention:call_object`: calling an object whose class defines `__call__`
- `convention:partial`: a name bound to `functools.partial(f, ...)` calls `f`
- `convention:alias`: a name bound to a function or method (`fn = obj.method`) calls it
- `convention:dunder`: an operator or subscript runs a special method such as `__add__` or `__getitem__`
- `convention:with`: a `with` block runs `__enter__` and `__exit__`
- `convention:property`: reading or assigning a property runs its getter or setter
- `convention:dispatch_literal`: a module-level dict of functions looked up by a literal key (`TABLE['k'](...)`)
- `convention:getattr_literal`: `getattr(obj, 'm')(...)` with a literal name
- `convention:import_literal`: a function of a module bound by `importlib.import_module('a.b')`

### `MethodCalls.site_kind`

- `call`: a call `f(x)`, `obj.m()`, `Cls()`
- `decorator`: a decorator `@d`, run when the definition runs
- `operator`: an operator such as `a + b`, `a == b`, `a += b`, `x in c`, dispatched to a special method
- `subscript`: `a[k]` or `a[k] = v`, dispatched to `__getitem__` or `__setitem__`
- `with`: a `with` block, dispatched to `__enter__` and `__exit__`
- `attribute_get`: reading a property `p.full_name`, dispatched to its getter
- `attribute_set`: assigning a property `p.full_name = x`, dispatched to its setter

### `CrossRepoCalls.site_kind`

The same values as `MethodCalls.site_kind`.

### `PossiblyCalls.reason`

- `ambiguous`: several targets inside the repository remain
- `union`: the receiver's type is a union (`A | B`), each member giving a target
- `mixed`: targets inside and outside the repository are mixed
- `conditional-binding`: the name is bound differently in branches (`try`/`except`, `if`)
- `stdlib-shadow`: a top-level module of the repository has a standard library module's name
- `duplicate-package`: the module path has two or more providers (the unit's own import roots, in-repo dependencies, visible peers, the environment's site-packages); which one runs depends on install order
- `decorated`: the target has a decorator that may replace it
- `dispatch`: a dict of functions is looked up with a key that is not a literal
- `override`: an abstract method has two or more implementations
- `cls-dispatch`: `cls()` or `type(self)()` runs different `__init__` methods in subclasses
- `name-heuristic`: unresolved; the candidates are only functions with the same name

### `ClassInherits.kind`

- `extends`: the only kind

### `CrossRepoRef.kind`

- `import`: the source file imports the target module or class
- `extends`: the source class has the target class as a base
- `new`: code of the source class constructs the target class

### `LgNodes.kind`

- `function`: a node that runs a function (`add_node("name", fn)`, `add_node(fn)`); `LgNodeRuns` names the function when it resolved
- `subgraph`: a node that is a compiled graph (`add_node("name", builder.compile())`); `LgNodeInvokesGraph` names the graph
- `start`: the `__start__` pseudo node (`START`)
- `end`: the `__end__` pseudo node (`END`)

### `LgEdges.kind`

- `static`: `add_edge`, `set_entry_point`, `set_finish_point`, or two consecutive nodes of `add_sequence`
- `conditional`: one branch of `add_conditional_edges` or `set_conditional_entry_point`

### `LgNodeRuns.role`

- `action`: the function the node runs
- `router`: the router of a conditional edge that leaves the node: it runs after the node and picks the next one

### `ApiRoutes.method`

- `GET`: `@<app>.get(...)`, or `GET` in `methods=[...]`
- `POST`: `@<app>.post(...)`, or `POST` in `methods=[...]`
- `PUT`: `@<app>.put(...)`, or `PUT` in `methods=[...]`
- `PATCH`: `@<app>.patch(...)`, or `PATCH` in `methods=[...]`
- `DELETE`: `@<app>.delete(...)`, or `DELETE` in `methods=[...]`
- `OPTIONS`: `@<app>.options(...)`, or `OPTIONS` in `methods=[...]`
- `HEAD`: `@<app>.head(...)`, or `HEAD` in `methods=[...]`
- `TRACE`: `@<app>.trace(...)`, or `TRACE` in `methods=[...]`
- `WEBSOCKET`: `@<app>.websocket(...)`

### `Resources.kind`

- `firestore_collection`: a Firestore collection path, the deepest collection a `.collection`/`.document` chain names
- `firestore_collection_group`: a Firestore collection group (`collection_group("c")`)
- `langfuse_prompt`: a Langfuse prompt name
- `search_serving_config`: an Agent Search serving config resource name (`projects/.../servingConfigs/<id>`)
- `search_engine`: an Agent Search engine resource name (`projects/.../engines/<id>`)
- `search_data_store`: an Agent Search data store resource name (`projects/.../dataStores/<id>`)
- `tasks_queue`: a Cloud Tasks queue id, the literal third argument of `queue_path(...)`
- `env_var`: an environment variable that the code reads

### `MethodUsesResource.api`

- `collection`: `.collection(...)` named the deepest collection
- `document`: a `.document("a/b")` path named it
- `collection_group`: `.collection_group(...)`
- `get_prompt`: Langfuse `get_prompt(name, ...)`
- `create_prompt`: Langfuse `create_prompt(name=...)`
- `literal`: a string that is the whole resource name
- `serving_config_path`: the client library's `serving_config_path(...)` with literal arguments
- `data_store_path`: the client library's `data_store_path(...)` with literal arguments
- `queue_path`: Cloud Tasks `queue_path(...)`
- `environ`: `os.environ["X"]`
- `environ.get`: `os.environ.get("X", ...)`
- `getenv`: `os.getenv("X", ...)`

### `change` (CommitModifiesClass, CommitModifiesMethod)

- `added`: the target is new: the parent's snapshot is complete and has no node of that path and qualname
- `modified`: the target is in both snapshots; every change of a commit whose parent has no complete snapshot is `modified` too
- `deleted`: the commit removed the target, a node of the parent's snapshot

### `PullRequests.state`

- `open`: neither merged nor closed
- `closed`: closed without being merged
- `merged`: merged; every pull request read from git is merged

### `PullRequests.source`

- `git`: read from a commit subject on the first-parent history
- `github`: read from the GitHub API

### `Incidents.status`

- `open`: not resolved yet
- `resolved`: resolved; `resolved_at` says when

### `IncidentInvolves.role`

- `cause`: its code caused the incident
- `symptom`: it showed the failure (raised, logged or returned it) without causing it
