"""The agent skills: one folder per skill in .claude/skills/ (Claude Code) and a byte-identical
copy in .agents/skills/ (Antigravity).

`python -m graph_generator skill` renders the generated parts of the `gql` skill from the
schema, so they never drift from what Spanner holds: references/schema.md (every table, column
and edge of setup_spanner_graph.NODE_SPEC / EDGE_SPEC, with the enumerations of py_model) and
the schema-facts block of gql/SKILL.md between its BEGIN and END markers. Everything else in
the skills is written by hand. The command then copies every skill folder of .claude/skills/
to .agents/skills/, file for file. `skill --check` writes nothing and exits 1 while a rendered
part or a copy differs; tests/test_skill.py runs the same check.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import config
from .py_model import (CHANGE_KINDS, FIXED_VIA, HTTP_METHODS, INCIDENT_ROLES,
                       INCIDENT_STATUSES, LG_EDGE_KINDS, LG_NODE_KINDS, LG_NODE_ROLES,
                       POSSIBLY_REASONS, PR_SOURCES, PR_STATES, RESOURCE_APIS, RESOURCE_KINDS,
                       RULES, SITE_KINDS)
from .setup_spanner_graph import EDGE_SPEC, NODE_SPEC

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ("gql", "setup", "analysis", "impact")
QUERY_SKILL = "gql"
CLAUDE_SKILLS = Path(".claude", "skills")
AGENTS_SKILLS = Path(".agents", "skills")
SCHEMA_REFERENCE = Path("references", "schema.md")

GENERATED = "<!-- Generated from the schema by `python -m graph_generator skill`. Do not edit. -->"
FACTS_BEGIN = ("<!-- BEGIN schema facts: rendered by `python -m graph_generator skill`; "
               "do not edit between the markers -->")
FACTS_END = "<!-- END schema facts -->"

_TYPE = {"str": "STRING", "int": "INT64", "vec": "ARRAY<FLOAT64>"}

# What one row of each table is.
TABLES = {
    "Files": "One `.py` file of a scanned repository.",
    "Classes": "One class. Every file also has one `<module>` pseudo-class (`kind = 'module'`) "
               "whose methods are the file's module-level functions.",
    "Methods": "One function, method, lambda or property accessor. Every file also has one "
               "`<module>` pseudo-member (`member_kind = 'module_body'`) for its top-level code.",
    "Modules": "One functional topic that Gemini grouped files into (Phase 4). Not a Python "
               "module: the module name is `Files.module`.",
    "Directories": "One directory of a scanned repository.",
    "FileImports": "An executed import whose target is a file of the same repository. Imports "
                   "under `if TYPE_CHECKING:` are left out.",
    "FileDependsOn": "The source file reaches the target file through a certain import, call or "
                     "base class (`FileImports`, `MethodCalls`, `ClassInherits`); never itself.",
    "ClassInherits": "A base class confirmed inside the same repository.",
    "MethodCalls": "A confirmed call into a function or method of the same repository.",
    "PossiblyCalls": "A candidate target of a call that could not be confirmed. A call site with "
                     "more candidates than `POSSIBLY_CALLS_MAX_CANDIDATES` writes no rows.",
    "FileDefinesClass": "A file defines a class (its `<module>` pseudo-class included).",
    "ClassDefinesMethod": "A class defines a member (module-level functions belong to the "
                          "file's `<module>` pseudo-class).",
    "FileBelongsToModule": "A file belongs to a functional topic.",
    "DirContainsFile": "A directory holds a file directly.",
    "CrossRepoRef": "A class of another repository that the source imports, extends or "
                    "constructs. Written by `crossref`.",
    "CrossRepoCalls": "A call into a function or method of another repository. Written by "
                      "`crossref`.",
    "LgGraphs": "One LangGraph `StateGraph` built in the code: a name assigned once from "
                "`StateGraph(...)`, with its `add_node`, `add_edge` and similar calls. Framework "
                "layer (Phase 1.7), like the tables below.",
    "LgNodes": "One node of a graph, including its `__start__` and `__end__` pseudo nodes when "
               "an edge names them. `name` is the LangGraph node name, which is also the "
               "Langfuse span name of the node.",
    "LgStateKeys": "One key of a state schema class: an annotated assignment in its body or in "
                   "an in-repo base class.",
    "ApiRoutes": "One FastAPI route on a literal path: a decorator such as `@app.post(path)`, "
                 "`api_route`, `websocket` or `add_api_route`, with a same-file "
                 "`include_router` prefix.",
    "Resources": "One external resource named by a literal in the code: a Firestore collection, "
                 "a Langfuse prompt, an Agent Search resource, a Cloud Tasks queue or an "
                 "environment variable.",
    "LgGraphHasNode": "A graph holds a node.",
    "LgEdges": "A static or conditional edge between two nodes of one graph. A pair has one "
               "row per `kind` and `branch`.",
    "LgNodeRuns": "A node runs a function: its action, or the router of a conditional edge "
                  "that leaves it.",
    "LgNodeInvokesGraph": "A node runs another graph: a subgraph node, or a function node whose "
                          "own body calls `invoke`, `stream` or `batch` (or an async form) on "
                          "a compiled graph.",
    "LgNodeReadsKey": "A node's function reads a state key: `state[\"k\"]` or "
                      "`state.get(\"k\")` in its own body.",
    "LgNodeWritesKey": "A node's function writes a state key: a literal key of a dict it "
                       "returns.",
    "RouteHandledBy": "A route runs its handler function.",
    "MethodEnqueuesTo": "Code that creates a Cloud Tasks task whose literal method and URL path "
                        "match exactly one route of the repository.",
    "MethodUsesResource": "Code that names an external resource.",
    "Commits": "One commit on the first-parent history of a git checkout, written by "
               "`history`. History layer, like the tables below: `repo` is the base "
               "repository, while the code a commit changed is in its snapshot repository "
               "`<repo>@<sha12>`.",
    "PullRequests": "One pull request that a commit subject names: `Merge pull request #N "
                    "from ...` (a merge commit) or a trailing `(#N)` (a squash commit). When "
                    "`history` ran with a GitHub token, every pull request the GitHub API lists, "
                    "replacing the one read from git.",
    "Issues": "One issue of the repository on GitHub, read from the GitHub API by `history` "
              "when it ran with a GitHub token. Pull requests are not in this table.",
    "Incidents": "One incident: a failure that someone investigated, with its cause and fix. "
                 "Written by an outside tool, never by the pipeline; `repo` is the base "
                 "repository.",
    "CommitModifiesFile": "A commit changed a file of its snapshot, or deleted a file of its "
                          "parent's snapshot. Only a commit with a complete snapshot "
                          "(`Commits.snapshot`) has `CommitModifies*` rows.",
    "CommitModifiesClass": "A commit changed lines of a class body outside every method of "
                           "the class.",
    "CommitModifiesMethod": "A commit changed lines of a function or method (the innermost one "
                            "that holds each line), or of the file's `<module>` member for a "
                            "line outside every function and class. Code the commit deleted is "
                            "a node of the parent's snapshot (`change = 'deleted'`).",
    "CommitInPullRequest": "A commit whose subject names the pull request, or the commit that "
                           "the GitHub API names as a merged pull request's `merge_sha` (a "
                           "rebase merge names no number).",
    "PullRequestClosesIssue": "A pull request names the issue with a closing keyword (`Fixes "
                              "#N`, `closes: #N`, ...) in its description or in the message of a "
                              "commit linked to it. Written only with the GitHub API, and only "
                              "to an issue the API listed.",
    "IncidentCausedBy": "The commit that the incident's writer holds responsible.",
    "IncidentFixedBy": "The pull request that fixed the incident.",
    "IncidentInvolves": "A function or method that the incident involved, as its cause or as "
                        "a symptom: a node of a snapshot repository `<repo>@<sha12>`, so the "
                        "edge goes from the base repository into a snapshot.",
}

# Meaning of a column: "<table>.<column>", else "<column>" for every table that has it.
COLUMNS = {
    "repo": "Repository name. One graph holds several repositories; filter on it when names "
            "can repeat.",
    "summary": "",
    "embedding": "Vector written by Phase 10 for the pipeline's own use. Never return it.",
    **{f"{table}.embedding": "Never written (Phase 10 embeds Files, Classes and Modules; the "
                             "model `HistoryEmbedding` embeds PullRequests, Issues and "
                             "Incidents). Never return it."
       for table in ("Methods", "Directories", "LgGraphs", "LgNodes", "LgStateKeys",
                     "ApiRoutes", "Resources", "Commits")},
    **{f"{table}.embedding": f"Vector of the {text}, written by {writer} with the Spanner "
                             "model `HistoryEmbedding`: compare it with `COSINE_DISTANCE` "
                             "(cookbook H7). Never return it."
       for table, text, writer in (
           ("PullRequests", "title and the body", "`history`"),
           ("Issues", "title and the body", "`history`"),
           ("Incidents", "title, summary, root cause and error signature",
            "the incident's writer"))},
    "origin": "Where the file sits in its unit.",
    "distribution": "The owning unit's PEP 503 name (for example `iryo-billing`); empty when the "
                    "file belongs to no unit.",
    "decorators": "Decorators as a JSON array in a string; `[]` when none.",
    "start_line": "First line (1-based): the `def` line of a function; a decorated class "
                  "starts at its first decorator.",
    "end_line": "Last line (1-based).",
    "file_id": "ID of the file (a hash).",
    "class_id": "ID of the class (a hash).",
    "method_id": "ID of the method (a hash).",
    "module_id": "ID of the topic (a hash).",
    "dir_id": "ID of the directory (a hash).",
    "edge_id": "ID of the edge (a hash).",
    "Files.file_name": "Base name.",
    "Files.extension": "Always `.py`.",
    "Files.directory": "Repository-relative directory; empty for the root.",
    "Files.path": "Repository-relative path. Readable key, unique per repository.",
    "Files.module": "Dotted Python module name; a loose script's is its file stem.",
    "Files.summary": "Japanese summary written by the wiki track (Phase 2); empty when only the "
                     "graph track ran.",
    "Classes.name": "Simple name; repeats across modules.",
    "Classes.qualname": "PEP 3155 qualified name inside the module (`Outer.Inner`); "
                        "`<module>` for the pseudo-class.",
    "Classes.module": "Dotted Python module name of the defining file.",
    "Classes.fqcn": "`<module>.<qualname>`. Readable key.",
    "Classes.file_id": "The defining file (`Files.file_id`).",
    "Classes.metaclass": "Metaclass expression; empty when none.",
    "Classes.summary": "`<fqcn>: <kind>`, not a prose summary.",
    "Methods.name": "Simple name; repeats across classes and modules.",
    "Methods.class_id": "The owning class (`Classes.class_id`); the `<module>` pseudo-class for "
                        "module-level functions and top-level code.",
    "Methods.file_id": "The defining file (`Files.file_id`).",
    "Methods.qualname": "PEP 3155 qualified name inside the module: `Cls.method`, "
                        "`outer.<locals>.inner`, `outer.<locals>.<lambda@L>` (L its line), "
                        "`Cls.prop{get}` / `{set}` / `{del}`, `<module>` for top-level code.",
    "Methods.fqmn": "`<module>.<qualname>`. Readable key.",
    "Methods.signature": "Display form built from the parameters, `def name(a: T = ...) -> R` "
                         "with every default shown as `...`; `<module>` for top-level code.",
    "Methods.return_type": "Return annotation as written; empty when none.",
    "Methods.entry_points": "`[project.scripts]` / `[project.gui-scripts]` names that run it, as "
                            "a JSON array in a string; `[]` when none.",
    "Methods.summary": "The `fqmn` again, not a prose summary.",
    "Modules.name": "Topic name (Japanese). Readable key.",
    "Modules.summary": "Japanese topic summary written by the wiki track (Phase 5).",
    "Directories.name": "Base name of the directory only; repeats. A file's directory path is "
                        "`Files.directory`.",
    "Directories.summary": "Japanese directory summary written by the wiki track (Phase 3).",
    "FileImports.source_file": "Source end: the importing file.",
    "FileImports.target": "Destination end: the imported file.",
    "FileImports.import": "The imported module name.",
    "FileImports.resolution": "Provenance of the resolved import; values as in "
                              "`MethodCalls.resolution`.",
    "FileDependsOn.source_file": "Source end: the dependent file.",
    "FileDependsOn.target_file": "Destination end: the file depended on.",
    "FileDependsOn.resolution": "Always `resolved`.",
    "ClassInherits.child_class": "Source end: the subclass.",
    "ClassInherits.parent_class": "Destination end: the base class.",
    "ClassInherits.resolution": "Provenance of the resolved base; values as in "
                                "`MethodCalls.resolution`.",
    "MethodCalls.caller_method": "Source end: the code that runs the call site.",
    "MethodCalls.callee_method": "Destination end: the function or method called.",
    "MethodCalls.callee_name": "The name written at the call site.",
    "MethodCalls.call_line": "Line of the call site in the caller's file.",
    "PossiblyCalls.caller_method": "Source end: the code that runs the call site.",
    "PossiblyCalls.callee_method": "Destination end: one candidate.",
    "PossiblyCalls.callee_name": "The name written at the call site.",
    "PossiblyCalls.candidate_count": "How many candidates the call site has.",
    "FileDefinesClass.file_id": "Source end: the file.",
    "FileDefinesClass.class_id": "Destination end: the class.",
    "ClassDefinesMethod.class_id": "Source end: the class.",
    "ClassDefinesMethod.method_id": "Destination end: the member.",
    "FileBelongsToModule.file_id": "Source end: the file.",
    "FileBelongsToModule.module_id": "Destination end: the topic.",
    "DirContainsFile.dir_id": "Source end: the directory.",
    "DirContainsFile.file_id": "Destination end: the file.",
    "CrossRepoRef.source_class": "Source end: the importing file's `<module>` pseudo-class "
                                 "(`import`), the subclass (`extends`) or the class whose code "
                                 "constructs (`new`).",
    "CrossRepoRef.target_class": "Destination end: the class (or `<module>` pseudo-class of the "
                                 "module) in the other repository.",
    "CrossRepoRef.source_repo": "Repository of the source end.",
    "CrossRepoRef.target_repo": "Repository of the destination end.",
    "CrossRepoRef.symbol": "Full name of the target: the module, or `<module>.<qualname>`.",
    "CrossRepoCalls.caller_method": "Source end: the code that runs the call site.",
    "CrossRepoCalls.callee_method": "Destination end: the function or method of the other "
                                    "repository.",
    "CrossRepoCalls.source_repo": "Repository of the caller.",
    "CrossRepoCalls.target_repo": "Repository of the callee.",
    "CrossRepoCalls.symbol": "Full name of the callee: `<module>.<qualname>`.",
    "LgGraphs.graph_id": "ID of the graph (a hash).",
    "LgGraphs.name": "`compile(name=...)` when literal, else the holder's qualname; for a graph "
                     "built at module level, the variable.",
    "LgGraphs.holder": "Qualname of the member that builds the graph (`<module>` at module "
                       "level).",
    "LgGraphs.state_schema": "The state schema argument of `StateGraph(...)` as written.",
    "LgGraphs.file_id": "The file that builds the graph (`Files.file_id`).",
    "LgGraphs.line": "Line of the `StateGraph(...)` call.",
    "LgNodes.lg_node_id": "ID of the node (a hash).",
    "LgNodes.name": "The LangGraph node name, which is also the Langfuse span name of the node; "
                    "`__start__` and `__end__` for the pseudo nodes.",
    "LgNodes.path": "The node's name prefixed with the path of the node that runs its graph "
                    "(`brain/retrieve`); the bare name when no node, or more than one, runs "
                    "the graph. Readable key.",
    "LgNodes.graph_id": "The graph that holds the node (`LgGraphs.graph_id`).",
    "LgNodes.file_id": "The file that builds the node's graph (`Files.file_id`).",
    "LgNodes.line": "Line of the call that declares the node; for a pseudo node, of the first "
                    "edge call that names it.",
    "LgStateKeys.state_key_id": "ID of the key (a hash).",
    "LgStateKeys.name": "The key as written in the schema class.",
    "LgStateKeys.schema_class": "`fqcn` of the graph's state schema class; an inherited key is "
                                "listed under that class too.",
    "LgStateKeys.type": "The annotation as written.",
    "LgStateKeys.reducer": "The second argument of `Annotated[...]` (`operator.add`); empty "
                           "when none.",
    "LgStateKeys.file_id": "The file of the schema class (`Files.file_id`).",
    "ApiRoutes.route_id": "ID of the route (a hash).",
    "ApiRoutes.path": "Full path, with the router's prefix and a same-file `include_router` "
                      "prefix in front. Readable key, with `method`.",
    "ApiRoutes.app": "`<scope>.<variable>` of the `FastAPI(...)` or `APIRouter(...)` that "
                     "declares the route (`create_app.app`).",
    "ApiRoutes.file_id": "The file that registers the route (`Files.file_id`).",
    "ApiRoutes.line": "Line of the registration: the decorator or the `add_api_route` call.",
    "Resources.resource_id": "ID of the resource (a hash).",
    "Resources.name": "The resource name, `*` for each part that is not literal "
                      "(`conversations/*/messages`). Readable key, with `kind`.",
    "LgGraphHasNode.graph_id": "Source end: the graph.",
    "LgGraphHasNode.lg_node_id": "Destination end: the node.",
    "LgEdges.source_node": "Source end: the node the edge leaves.",
    "LgEdges.target_node": "Destination end: the node the edge enters.",
    "LgEdges.branch": "Empty for a static edge. For a conditional edge, the `path_map` key as "
                      "written; without a `path_map`, the router's return value, the target's "
                      "name.",
    "LgEdges.router": "`fqmn` of the router function of a conditional edge; empty for a static "
                      "edge or a router that did not resolve.",
    "LgEdges.line": "Line of the call that adds the edge.",
    "LgNodeRuns.lg_node_id": "Source end: the node.",
    "LgNodeRuns.method_id": "Destination end: the function or method it runs.",
    "LgNodeInvokesGraph.lg_node_id": "Source end: the node.",
    "LgNodeInvokesGraph.graph_id": "Destination end: the graph it runs.",
    "LgNodeReadsKey.lg_node_id": "Source end: the node.",
    "LgNodeReadsKey.state_key_id": "Destination end: the state key.",
    "LgNodeReadsKey.line": "Line of the first read.",
    "LgNodeWritesKey.lg_node_id": "Source end: the node.",
    "LgNodeWritesKey.state_key_id": "Destination end: the state key.",
    "LgNodeWritesKey.line": "Line of the first write found: the key in a returned dict, or a "
                            "`name[\"k\"] = ...` assignment to the returned dict.",
    "RouteHandledBy.route_id": "Source end: the route.",
    "RouteHandledBy.method_id": "Destination end: the handler.",
    "MethodEnqueuesTo.method_id": "Source end: the code that calls `create_task`.",
    "MethodEnqueuesTo.route_id": "Destination end: the one route with the task's method and "
                                 "path.",
    "MethodEnqueuesTo.http_method": "The task's HTTP method (`POST` when the code gives none).",
    "MethodEnqueuesTo.url_path": "The path of the task's URL, without the query string.",
    "MethodEnqueuesTo.queue": "The literal queue id of `queue_path(...)` in the method or in "
                              "its class's `__init__`; empty when not literal.",
    "MethodEnqueuesTo.call_line": "Line of the method's first `create_task` call.",
    "MethodUsesResource.method_id": "Source end: the code that names the resource.",
    "MethodUsesResource.resource_id": "Destination end: the resource.",
    "MethodUsesResource.call_line": "Line of the first use in that code.",
    "commit_id": "ID of the commit (a hash).",
    "pr_id": "ID of the pull request (a hash).",
    "issue_id": "ID of the issue (a hash).",
    "incident_id": "ID of the incident (a hash).",
    "lines_added": "Lines the commit added to the target.",
    "lines_deleted": "Lines the commit deleted from the target.",
    "Commits.sha": "Full 40-character commit SHA. Readable key; `STARTS_WITH(sha, @sha)` also "
                   "takes a 12-character prefix.",
    "Commits.short_sha": "The first 12 characters of `sha`.",
    "Commits.parent_sha": "SHA of the first parent; empty for the root commit.",
    "Commits.position": "Depth on the first-parent chain: 1 for the root commit, the parent's "
                        "plus 1 otherwise. Compare positions within one repository only.",
    "Commits.author": "Author name, without the e-mail address.",
    "Commits.committed_at": "Commit time in UTC, `YYYY-MM-DDTHH:MM:SSZ`.",
    "Commits.subject": "The message's subject line.",
    "Commits.message": "The whole message, cut at 4,000 characters.",
    "Commits.files": "Every path the commit changed, as a JSON array in a string: files of any "
                     "kind, also those without a `CommitModifiesFile` row.",
    "Commits.pr_number": "Number of the pull request the subject names; 0 when none.",
    "Commits.snapshot": "The commit's complete snapshot repository (`<repo>@<sha12>`), set by "
                        "`history --indexed`; empty while the commit has none. Only a commit "
                        "with a snapshot has `CommitModifies*` rows.",
    "Commits.repo": "The base repository name, never a snapshot's `<repo>@<sha12>`.",
    "PullRequests.number": "Pull request number. Readable key.",
    "PullRequests.title": "Title. From git: the first line after the subject of a merge commit, "
                          "or a squash commit's subject without ` (#N)`.",
    "PullRequests.author": "Author's login; empty when read from git.",
    "PullRequests.merged_at": "Merge time in UTC, `YYYY-MM-DDTHH:MM:SSZ`; from git, the "
                              "commit's time; empty when not merged.",
    "PullRequests.merge_sha": "SHA of the commit that merged it: the merge commit, the squashed "
                              "commit, or the commit a rebase moved the branch to; empty when "
                              "not merged.",
    "PullRequests.url": "`https://github.com/<owner>/<name>/pull/<number>` when the repository "
                        "is on GitHub (its `origin` remote, or `history --github`); empty "
                        "otherwise.",
    "PullRequests.body": "Description, cut at 4,000 characters; empty when read from git.",
    "PullRequests.repo": "The base repository name.",
    "CommitModifiesFile.commit_id": "Source end: the commit.",
    "CommitModifiesFile.file_id": "Destination end: the file.",
    "CommitModifiesClass.commit_id": "Source end: the commit.",
    "CommitModifiesClass.class_id": "Destination end: the class.",
    "CommitModifiesMethod.commit_id": "Source end: the commit.",
    "CommitModifiesMethod.method_id": "Destination end: the function, method or `<module>` "
                                      "member.",
    "CommitInPullRequest.commit_id": "Source end: the commit.",
    "CommitInPullRequest.pr_id": "Destination end: the pull request.",
    "Issues.number": "Issue number; issues and pull requests share one sequence of numbers.",
    "Issues.title": "Title.",
    "Issues.state": "`open` or `closed`, as GitHub reports it.",
    "Issues.labels": "Label names as a JSON array in a string; `[]` when none.",
    "Issues.created_at": "Creation time in UTC, `YYYY-MM-DDTHH:MM:SSZ`.",
    "Issues.closed_at": "Closing time in UTC, `YYYY-MM-DDTHH:MM:SSZ`; empty while open.",
    "Issues.url": "`https://github.com/<owner>/<name>/issues/<number>`.",
    "Issues.body": "Description, cut at 4,000 characters.",
    "Issues.repo": "The base repository name.",
    "Incidents.incident_key": "The writer's own key for the incident, unique per base "
                              "repository. Readable key.",
    "Incidents.title": "Title.",
    "Incidents.summary": "What happened, in the writer's words.",
    "Incidents.root_cause": "The cause found.",
    "Incidents.started_at": "Start time in UTC, `YYYY-MM-DDTHH:MM:SSZ`.",
    "Incidents.resolved_at": "Resolution time in UTC, `YYYY-MM-DDTHH:MM:SSZ`; empty while "
                             "open.",
    "Incidents.issue_number": "Number of the GitHub issue that tracks the incident; 0 when "
                              "none.",
    "Incidents.issue_url": "URL of that issue; empty when none.",
    "Incidents.revision": "The deployed revision that failed, as the platform names it; empty "
                          "when unknown.",
    "Incidents.sha": "Full 40-character SHA of the failing commit: cookbook H1 gives the "
                     "snapshot to read for it.",
    "Incidents.lg_node": "`LgNodes.path` of the LangGraph node where the failure showed, such "
                         "as `brain/retrieve`; empty when none.",
    "Incidents.error_signature": "A short form of the error, such as the exception type and "
                                 "message.",
    "Incidents.repo": "The base repository name, never a snapshot's `<repo>@<sha12>`.",
    "PullRequestClosesIssue.pr_id": "Source end: the pull request.",
    "PullRequestClosesIssue.issue_id": "Destination end: the issue.",
    "IncidentCausedBy.incident_id": "Source end: the incident.",
    "IncidentCausedBy.commit_id": "Destination end: the commit held responsible.",
    "IncidentCausedBy.confidence": "How sure the writer is, from 0 to 100.",
    "IncidentFixedBy.incident_id": "Source end: the incident.",
    "IncidentFixedBy.pr_id": "Destination end: the pull request.",
    "IncidentInvolves.incident_id": "Source end: the incident.",
    "IncidentInvolves.method_id": "Destination end: the function or method, a node of a "
                                  "snapshot repository.",
}

# Enumerated values with their meaning, keyed like COLUMNS.
MEMBER_KINDS = {
    "function": "a `def` outside a class body: a module-level function or one nested in "
                "another function",
    "method": "a `def` in a class body that is none of the kinds below",
    "classmethod": "a method decorated with `@classmethod`",
    "staticmethod": "a method decorated with `@staticmethod`",
    "property_get": "a property getter (`@property`), qualname `Cls.prop{get}`",
    "property_set": "a property setter (`@prop.setter`), qualname `Cls.prop{set}`",
    "property_del": "a property deleter (`@prop.deleter`), qualname `Cls.prop{del}`",
    "lambda": "a lambda, qualname `outer.<locals>.<lambda@L>` with L its line",
    "module_body": "the file's top-level code, qualname `<module>`: the caller of every call "
                   "made at module level",
}
CLASS_KINDS = {
    "class": "an ordinary class",
    "protocol": "a `typing.Protocol` subclass",
    "abc": "an `ABC` subclass or a class with `metaclass=ABCMeta`",
    "dataclass": "a class decorated with `@dataclass`",
    "enum": "an `Enum` family subclass (`Enum`, `IntEnum`, `StrEnum`, `Flag`, `IntFlag`)",
    "namedtuple": "a `NamedTuple` subclass",
    "typeddict": "a `TypedDict` subclass",
    "exception": "a class whose name or a base's name ends in `Error` or `Exception`",
    "module": "the file's `<module>` pseudo-class",
}
ORIGINS = {
    "package": "a file inside an import root of its unit",
    "script": "a file outside every import root (its module name is the file stem)",
    "test": "a file under a `tests` or `test` directory, `test_*.py`, `*_test.py` or "
            "`conftest.py`",
}
_RULE_MEANING = {
    "init": "`C(...)` runs a certain in-repo `__init__` of the class C",
    "cls": "`cls(...)` or `type(self)(...)` runs one `__init__` for the class and every subclass",
    "call_object": "calling an object whose class defines `__call__`",
    "partial": "a name bound to `functools.partial(f, ...)` calls `f`",
    "alias": "a name bound to a function or method (`fn = obj.method`) calls it",
    "dunder": "an operator or subscript runs a special method such as `__add__` or "
              "`__getitem__`",
    "with": "a `with` block runs `__enter__` and `__exit__`",
    "property": "reading or assigning a property runs its getter or setter",
    "dispatch_literal": "a module-level dict of functions looked up by a literal key "
                        "(`TABLE['k'](...)`)",
    "getattr_literal": "`getattr(obj, 'm')(...)` with a literal name",
    "import_literal": "a function of a module bound by `importlib.import_module('a.b')`",
}
_VIA_MEANING = {
    "lsp": "pyright's definition location, checked by the rules and gates",
    "iface-impl": "the one implementation of an abstract method; always comes with the `lsp` "
                  "edge to the abstract method itself",
    "import-table": "import statements alone, used when pyright could not run for the file",
}
RESOLUTIONS = {**{via: _VIA_MEANING[via] for via in FIXED_VIA if via != "none"},
               **{f"convention:{rule}": _RULE_MEANING[rule] for rule in RULES}}
SITE_MEANINGS = {
    "call": "a call `f(x)`, `obj.m()`, `Cls()`",
    "decorator": "a decorator `@d`, run when the definition runs",
    "operator": "an operator such as `a + b`, `a == b`, `a += b`, `x in c`, dispatched to a "
                "special method",
    "subscript": "`a[k]` or `a[k] = v`, dispatched to `__getitem__` or `__setitem__`",
    "with": "a `with` block, dispatched to `__enter__` and `__exit__`",
    "attribute_get": "reading a property `p.full_name`, dispatched to its getter",
    "attribute_set": "assigning a property `p.full_name = x`, dispatched to its setter",
}
CALL_SITE_KINDS = {k: SITE_MEANINGS[k] for k in SITE_KINDS if k not in ("base", "import")}
_REASON_MEANING = {
    "ambiguous": "several targets inside the repository remain",
    "union": "the receiver's type is a union (`A | B`), each member giving a target",
    "mixed": "targets inside and outside the repository are mixed",
    "conditional-binding": "the name is bound differently in branches (`try`/`except`, `if`)",
    "stdlib-shadow": "a top-level module of the repository has a standard library module's name",
    "duplicate-package": "the module path has two or more providers (the unit's own import "
                         "roots, in-repo dependencies, visible peers, the environment's "
                         "site-packages); which one runs depends on install order",
    "decorated": "the target has a decorator that may replace it",
    "dispatch": "a dict of functions is looked up with a key that is not a literal",
    "override": "an abstract method has two or more implementations",
    "cls-dispatch": "`cls()` or `type(self)()` runs different `__init__` methods in subclasses",
    "name-heuristic": "unresolved; the candidates are only functions with the same name",
}
REASONS = {reason: _REASON_MEANING[reason] for reason in POSSIBLY_REASONS}
_LG_NODE_KIND_MEANING = {
    "function": "a node that runs a function (`add_node(\"name\", fn)`, `add_node(fn)`); "
                "`LgNodeRuns` names the function when it resolved",
    "subgraph": "a node that is a compiled graph (`add_node(\"name\", builder.compile())`); "
                "`LgNodeInvokesGraph` names the graph",
    "start": "the `__start__` pseudo node (`START`)",
    "end": "the `__end__` pseudo node (`END`)",
}
_LG_EDGE_KIND_MEANING = {
    "static": "`add_edge`, `set_entry_point`, `set_finish_point`, or two consecutive nodes of "
              "`add_sequence`",
    "conditional": "one branch of `add_conditional_edges` or `set_conditional_entry_point`",
}
_LG_NODE_ROLE_MEANING = {
    "action": "the function the node runs",
    "router": "the router of a conditional edge that leaves the node: it runs after the node "
              "and picks the next one",
}
_HTTP_METHOD_MEANING = {
    **{m: f"`@<app>.{m.lower()}(...)`, or `{m}` in `methods=[...]`"
       for m in HTTP_METHODS if m != "WEBSOCKET"},
    "WEBSOCKET": "`@<app>.websocket(...)`",
}
_RESOURCE_KIND_MEANING = {
    "firestore_collection": "a Firestore collection path, the deepest collection a "
                            "`.collection`/`.document` chain names",
    "firestore_collection_group": "a Firestore collection group (`collection_group(\"c\")`)",
    "langfuse_prompt": "a Langfuse prompt name",
    "search_serving_config": "an Agent Search serving config resource name "
                             "(`projects/.../servingConfigs/<id>`)",
    "search_engine": "an Agent Search engine resource name (`projects/.../engines/<id>`)",
    "search_data_store": "an Agent Search data store resource name "
                         "(`projects/.../dataStores/<id>`)",
    "tasks_queue": "a Cloud Tasks queue id, the literal third argument of `queue_path(...)`",
    "env_var": "an environment variable that the code reads",
}
_RESOURCE_API_MEANING = {
    "collection": "`.collection(...)` named the deepest collection",
    "document": "a `.document(\"a/b\")` path named it",
    "collection_group": "`.collection_group(...)`",
    "get_prompt": "Langfuse `get_prompt(name, ...)`",
    "create_prompt": "Langfuse `create_prompt(name=...)`",
    "literal": "a string that is the whole resource name",
    "serving_config_path": "the client library's `serving_config_path(...)` with literal "
                           "arguments",
    "data_store_path": "the client library's `data_store_path(...)` with literal arguments",
    "queue_path": "Cloud Tasks `queue_path(...)`",
    "environ": "`os.environ[\"X\"]`",
    "environ.get": "`os.environ.get(\"X\", ...)`",
    "getenv": "`os.getenv(\"X\", ...)`",
}
_CHANGE_MEANING = {
    "added": "the target is new: the parent's snapshot is complete and has no node of that "
             "path and qualname",
    "modified": "the target is in both snapshots; every change of a commit whose parent has no "
                "complete snapshot is `modified` too",
    "deleted": "the commit removed the target, a node of the parent's snapshot",
}
_PR_STATE_MEANING = {
    "open": "neither merged nor closed",
    "closed": "closed without being merged",
    "merged": "merged; every pull request read from git is merged",
}
_PR_SOURCE_MEANING = {
    "git": "read from a commit subject on the first-parent history",
    "github": "read from the GitHub API",
}
_INCIDENT_STATUS_MEANING = {
    "open": "not resolved yet",
    "resolved": "resolved; `resolved_at` says when",
}
_INCIDENT_ROLE_MEANING = {
    "cause": "its code caused the incident",
    "symptom": "it showed the failure (raised, logged or returned it) without causing it",
}
VALUES = {
    "Methods.member_kind": MEMBER_KINDS,
    "Classes.kind": CLASS_KINDS,
    "origin": ORIGINS,
    "MethodCalls.resolution": RESOLUTIONS,
    "MethodCalls.site_kind": CALL_SITE_KINDS,
    "CrossRepoCalls.site_kind": CALL_SITE_KINDS,
    "PossiblyCalls.reason": REASONS,
    "ClassInherits.kind": {"extends": "the only kind"},
    "CrossRepoRef.kind": {
        "import": "the source file imports the target module or class",
        "extends": "the source class has the target class as a base",
        "new": "code of the source class constructs the target class",
    },
    "LgNodes.kind": {kind: _LG_NODE_KIND_MEANING[kind] for kind in LG_NODE_KINDS},
    "LgEdges.kind": {kind: _LG_EDGE_KIND_MEANING[kind] for kind in LG_EDGE_KINDS},
    "LgNodeRuns.role": {role: _LG_NODE_ROLE_MEANING[role] for role in LG_NODE_ROLES},
    "ApiRoutes.method": {method: _HTTP_METHOD_MEANING[method] for method in HTTP_METHODS},
    "Resources.kind": {kind: _RESOURCE_KIND_MEANING[kind] for kind in RESOURCE_KINDS},
    "MethodUsesResource.api": {api: _RESOURCE_API_MEANING[api] for api in RESOURCE_APIS},
    "change": {kind: _CHANGE_MEANING[kind] for kind in CHANGE_KINDS},
    "PullRequests.state": {state: _PR_STATE_MEANING[state] for state in PR_STATES},
    "PullRequests.source": {source: _PR_SOURCE_MEANING[source] for source in PR_SOURCES},
    "Incidents.status": {status: _INCIDENT_STATUS_MEANING[status]
                         for status in INCIDENT_STATUSES},
    "IncidentInvolves.role": {role: _INCIDENT_ROLE_MEANING[role] for role in INCIDENT_ROLES},
}
READABLE_KEYS = ("Methods.fqmn", "Classes.fqcn", "Files.path", "Files.module", "Modules.name",
                 "LgNodes.path", "ApiRoutes.path", "Resources.name", "Commits.sha",
                 "PullRequests.number", "Incidents.incident_key")


def _lookup(mapping: dict, table: str, column: str):
    return mapping.get(f"{table}.{column}", mapping.get(column))


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _spec(table: str) -> list[tuple[str, str]]:
    return (NODE_SPEC.get(table) or EDGE_SPEC[table])[1]


def _properties(table: str) -> list[str]:
    rows = ["| Property | Type | Meaning |", "|---|---|---|"]
    for column, code in _spec(table):
        note = _lookup(COLUMNS, table, column) or ""
        values = _lookup(VALUES, table, column)
        if values:
            note = (note + " " if note else "") + "Values: " + ", ".join(f"`{v}`" for v in values) + "."
        rows.append(f"| `{column}` | `{_TYPE[code]}` | {_cell(note)} |")
    return rows


def _edges_at(node: str) -> list[str]:
    out = [f"`{e}` → `{d}`" for e, (_pk, _c, (_sc, s), (_dc, d)) in EDGE_SPEC.items() if s == node]
    into = [f"`{e}` ← `{s}`" for e, (_pk, _c, (_sc, s), (_dc, d)) in EDGE_SPEC.items() if d == node]
    return [f"Edges out: {', '.join(out) or '(none)'}.", "",
            f"Edges in: {', '.join(into) or '(none)'}."]


def _value_sections() -> list[str]:
    out = ["## Values", "", "Every value an enumerated property takes, with its meaning.", ""]
    seen: dict[int, str] = {}
    for key, values in VALUES.items():
        if "." in key:
            title = f"`{key}`"
        else:
            tables = [t for t in (*NODE_SPEC, *EDGE_SPEC) if key in dict(_spec(t))]
            title = f"`{key}` ({', '.join(tables)})"
        if id(values) in seen:
            out += [f"### {title}", "", f"The same values as {seen[id(values)]}.", ""]
            continue
        seen[id(values)] = title
        out += [f"### {title}", ""] + [f"- `{v}`: {meaning}" for v, meaning in values.items()] + [""]
    return out


def schema_reference() -> str:
    """references/schema.md: every table, property and edge direction, then every value."""
    out = ["# The code graph schema", "", GENERATED, "",
           f"{len(NODE_SPEC)} node tables and {len(EDGE_SPEC)} edge tables in the property graph "
           f"(default name `{config.GRAPH_NAME_DEFAULT}`). Every table is a label of the same "
           "name, and its columns are the label's properties. The `*_id` columns are hashes: "
           "match nodes on their readable keys "
           f"({', '.join(f'`{k}`' for k in READABLE_KEYS)}). An edge's ends are fixed by its "
           "table; draw it from source to destination as shown.", "",
           "## Node tables", ""]
    for table, (pk, _cols) in NODE_SPEC.items():
        out += [f"### `{table}`", "", f"{TABLES[table]} Key: `{pk}`.", ""]
        out += _properties(table) + [""] + _edges_at(table) + [""]
    out += ["## Edge tables", ""]
    for table, (_pk, _cols, (_sc, src), (_dc, dst)) in EDGE_SPEC.items():
        out += [f"### `{table}`: `{src}` → `{dst}`", "", TABLES[table], ""]
        out += _properties(table) + [""]
    out += _value_sections()
    return "\n".join(out).rstrip("\n") + "\n"


def _names(items) -> str:
    return ", ".join(f"`{i}`" for i in items)


def schema_facts() -> str:
    """The block of gql/SKILL.md between FACTS_BEGIN and FACTS_END."""
    edges = "; ".join(f"`{e}` (`{s}` → `{d}`)"
                      for e, (_pk, _c, (_sc, s), (_dc, d)) in EDGE_SPEC.items())
    lines = [
        FACTS_BEGIN,
        f"- **Graph:** `{config.GRAPH_NAME_DEFAULT}`, the default of `GRAPH_NAME`; every recipe "
        "uses it. If the repository's settings set another `GRAPH_NAME`, use that name instead.",
        f"- **Node labels:** {_names(NODE_SPEC)}. Every node has `repo`.",
        f"- **Edge labels:** {edges}.",
        f"- **Readable keys:** {_names(READABLE_KEYS)}, each with `repo`. "
        "The `*_id` columns are hashes; never ask a person for one.",
        "- **Certain edges:** `MethodCalls`, `ClassInherits`, `FileImports`, `FileDependsOn`. "
        f"`MethodCalls.resolution` is one of {_names(RESOLUTIONS)}.",
        f"- **Candidates:** `PossiblyCalls`, with `reason` ({_names(REASONS)}) and "
        "`candidate_count`.",
        f"- **Call site kinds** (`MethodCalls.site_kind`, `CrossRepoCalls.site_kind`): "
        f"{_names(CALL_SITE_KINDS)}.",
        "- **Framework layer:** `LgGraphs`, `LgNodes`, `LgStateKeys`, `ApiRoutes`, `Resources` "
        "and the edges between them and `Methods` come from Phase 1.7 and hold literal facts "
        "only: LangGraph graphs, nodes, edges and state keys, FastAPI routes, Cloud Tasks "
        "targets and external resource names written as literals. What is not literal is "
        "counted, never written. `LgNodes.name` is the LangGraph node name and the Langfuse "
        "span name.",
        "- **History layer:** `Commits`, `PullRequests` and the edges `CommitModifiesFile`, "
        "`CommitModifiesClass`, `CommitModifiesMethod` and `CommitInPullRequest` are written by "
        "`python -m graph_generator history` from git: the first-parent commits and the pull "
        "requests their subjects name. With a GitHub token, the GitHub API's pull requests "
        "replace those of the same number, and `Issues` and `PullRequestClosesIssue` are added. "
        "Their `repo` is the base repository, while the files, classes and methods a commit "
        "changed are nodes of a snapshot repository `<repo>@<sha12>`. Only a commit with a "
        "complete snapshot (`Commits.snapshot`) has `CommitModifies*` edges. `Incidents` and "
        "the edges `IncidentCausedBy`, `IncidentFixedBy` and `IncidentInvolves` are written by "
        "an outside tool, never by the pipeline; `IncidentInvolves` goes into a snapshot too.",
        "- **Search:** no full-text index. One model, `HistoryEmbedding`, embeds "
        "`PullRequests`, `Issues` and `Incidents`: compare with `COSINE_DISTANCE` in plain SQL, "
        "the query text embedded by `ML.PREDICT` (cookbook H7), and never the `embedding` of "
        "another table. Otherwise find nodes by a readable key, or by part of a name with "
        "`STARTS_WITH`, `ENDS_WITH`, `REGEXP_CONTAINS` or `LIKE`. Never return `embedding`.",
        "- **Every table, property and value:** [references/schema.md](references/schema.md).",
        FACTS_END,
    ]
    return "\n".join(lines)


def skill_md(current: str) -> str:
    """*current* gql/SKILL.md with its schema-facts block rendered again."""
    start, end = current.find(FACTS_BEGIN), current.find(FACTS_END)
    if start < 0 or end < start:
        raise ValueError("gql/SKILL.md has no schema-facts block (BEGIN and END markers)")
    return current[:start] + schema_facts() + current[end + len(FACTS_END):]


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def rendered(root: Path = ROOT) -> dict[Path, str]:
    """Repository-relative path -> the text it must hold (SKILL.md only when it exists)."""
    gql = CLAUDE_SKILLS / QUERY_SKILL
    files = {gql / SCHEMA_REFERENCE: schema_reference()}
    current = _read(root / gql / "SKILL.md")
    if current is not None:
        files[gql / "SKILL.md"] = skill_md(current)
    return files


def _files(folder: Path) -> dict[Path, bytes]:
    if not folder.is_dir():
        return {}
    return {p.relative_to(folder): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def copy_drift(root: Path = ROOT) -> list[Path]:
    """Files of .agents/skills/ that are missing, differ from or are absent in .claude/skills/."""
    out = []
    for name in SKILLS:
        want = _files(root / CLAUDE_SKILLS / name)
        have = _files(root / AGENTS_SKILLS / name)
        out += [AGENTS_SKILLS / name / rel for rel in sorted(set(want) | set(have))
                if want.get(rel) != have.get(rel)]
    return out


def stale(root: Path = ROOT) -> list[Path]:
    """Rendered files that differ from the schema, then copies that differ from .claude/skills/."""
    return [rel for rel, text in rendered(root).items() if _read(root / rel) != text] + \
        copy_drift(root)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def render(root: Path = ROOT) -> list[Path]:
    """Rewrite the rendered files, then make .agents/skills/ a copy of .claude/skills/.
    Returns the repository-relative paths written or removed."""
    changed = []
    for rel, text in rendered(root).items():
        if _read(root / rel) != text:
            _write(root / rel, text.encode("utf-8"))
            changed.append(rel)
    for rel in copy_drift(root):
        source = root / CLAUDE_SKILLS / rel.relative_to(AGENTS_SKILLS)
        if source.is_file():
            _write(root / rel, source.read_bytes())
        else:
            (root / rel).unlink()          # a file the hand-written skill no longer has
        changed.append(rel)
    return changed


def skill_command(check: bool = False, root: Path = ROOT) -> int:
    """`skill`: render and copy; `skill --check`: exit 1 while anything is stale."""
    if check:
        old = stale(root)
        for rel in old:
            print(f"stale: {rel.as_posix()}")
        print(f"skill: {'STALE, run python -m graph_generator skill' if old else 'up to date'}")
        return 1 if old else 0
    changed = render(root)
    for rel in changed:
        print(f"wrote: {rel.as_posix()}")
    print(f"skill: {len(changed)} files written; {', '.join(SKILLS)} up to date in "
          f"{CLAUDE_SKILLS.as_posix()}/ and {AGENTS_SKILLS.as_posix()}/")
    return 0
