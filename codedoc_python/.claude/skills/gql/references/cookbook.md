# Cookbook: GQL for a codedoc_python graph

Queries by job. `scripts/gql_lint.py` checks every graph query here against `NODE_SPEC` and
`EDGE_SPEC` in `graph_generator/setup_spanner_graph.py`: labels, properties, edge directions, RETURN
names, reserved words, `HAVING` and `embedding`. `tests/test_skill.py` runs it, so a schema change that
breaks a query fails the tests. `.venv/bin/python -m scripts.cookbook_live` runs every recipe through
the Spanner MCP server; it reads each `### ID. title` heading and the one query block under it, so keep
that shape when you add a recipe. On 2026-10-30 every recipe this file held that day (F1 to F4 and C1
to C28) ran through the server on a schema-only database without an error. On 2026-11-03 all 50
recipes here (F1 to F5, C1 to C28, L1 to L8, H1 to H9) ran through it on a database holding the
revision snapshots of one repository, again without an error: with sample values 26 ok, 21 empty and
3 no sample (C8, H6 and H8: that database had no topic, pull request or incident); with placeholder
values 26 ok and 24 empty ([connect.md](connect.md), "Checked live"). Whether each answer is right is
not checked yet.

Every value is a Spanner query parameter of type STRING: pass it in the `parameters` of
`execute_sql_readonly`, never inside the query text. Numbers (`LIMIT`, hop bounds) are written into the
query; a number given as a parameter, such as `@line`, is cast in the query. Keys are the readable
columns (`fqmn`, `fqcn`, `path`, `module`, `Modules.name`, in the framework layer `LgNodes.path`,
`ApiRoutes.path` with `method`, `Resources.name` with `kind`, and in the history layer `Commits.sha`,
`PullRequests.number` and `Incidents.incident_key`); the `*_id` columns are hashes. Every recipe names the default graph `code_graph_a`; use the
repository's `GRAPH_NAME` if it sets another. The recipes filter on `@repo` because names and paths
repeat across repositories; the few that do not say why. The history recipes filter on `@base_repo`
instead.

| Parameter | Value |
|---|---|
| `@repo` | a repository name as ingested (C1 lists them) |
| `@fqmn` | the `fqmn` of a function or method, `<module>.<qualname>` |
| `@fqcn` | the `fqcn` of a class |
| `@path` | a repo-relative file path (`Files.path`) |
| `@module` | a Python module name (`Files.module`) |
| `@distribution` | a distribution's PEP 503 name (C1 lists them) |
| `@topic` | a topic name (`Modules.name`; C7 lists them) |
| `@dir` | a repo-relative directory (`Files.directory`; empty for the repository root) |
| `@part` | part of a name or a word: an RE2 pattern in lower case (F2), a plain word (F4) |
| `@line` | a 1-based line number, passed as a string (F5) |
| `@node` | a LangGraph node's `LgNodes.path`, such as `brain/retrieve` (L1 lists them) |
| `@key` | a state key's name (`LgStateKeys.name`) |
| `@kind` | a resource kind (`Resources.kind`; the values are in [schema.md](schema.md)) |
| `@resource` | a resource name as stored (`Resources.name`, `*` for each part that is not literal) |
| `@base_repo` | a base repository name as `Commits.repo` holds it, without `@<sha12>` (H1 to H9) |
| `@sha` | a commit SHA in lower case: all 40 hexadecimal characters, or the first 12 (H1 to H4) |
| `@pr` | a pull request number, passed as a string (H6) |
| `@text` | text to compare with past incidents, such as an error message or a symptom (H7) |
| `@incident` | an incident's `incident_key` (H8) |

## Find

### F1. A node by its key

```gql
GRAPH code_graph_a
MATCH (m:Methods {fqmn: @fqmn}), (f:Files)
WHERE m.repo = @repo AND f.file_id = m.file_id
RETURN m.fqmn AS fqmn, m.member_kind AS member_kind, m.signature AS signature, f.path AS path,
       m.start_line AS start_line, m.end_line AS end_line, m.distribution AS distribution
LIMIT 20
```

Where a function or method is defined: cite `path:start_line`. A class: `(c:Classes {fqcn: @fqcn})`
with the same `file_id` join, returning `c.kind`, `c.decorators` and `c.metaclass`. A file:
`(f:Files {path: @path})`, returning `f.module`, `f.distribution`, `f.origin` and `f.summary`. A Python
module: `(f:Files {module: @module})`. More than one row means the key repeats inside the repository:
tell the rows apart by `path` and `distribution`. No row: look for the name with F2, and check `@repo`
with C1.

### F2. Part of a name

```gql
GRAPH code_graph_a
MATCH (m:Methods), (f:Files)
WHERE m.repo = @repo AND REGEXP_CONTAINS(LOWER(m.name), @part) AND f.file_id = m.file_id
RETURN m.fqmn AS fqmn, m.member_kind AS member_kind, f.path AS path, m.start_line AS start_line
ORDER BY fqmn
LIMIT 50
```

`@part` is an RE2 pattern in lower case: `fee` anywhere in the name, `^calc` at its start, `_page$` at
its end, `fee|price` for either. For a plain substring, whatever characters it holds, use
`STRPOS(LOWER(m.name), LOWER(@part)) > 0`; `STARTS_WITH` and `ENDS_WITH` work as well.
Classes: `(c:Classes)` filtered on `LOWER(c.name)`, returning `c.fqcn` and `c.kind`. Files:
`(f:Files)` filtered on `LOWER(f.path)`. To match module names too, test `LOWER(m.fqmn)` instead of
`LOWER(m.name)`. There is no full-text index, so the filter reads every method of the repository:
count first with `RETURN COUNT(*) AS hits` when the pattern is short.

### F3. Everything around one node

```gql
GRAPH code_graph_a
MATCH (m:Methods {fqmn: @fqmn})-[e]-(n)
WHERE m.repo = @repo
RETURN ARRAY_TO_STRING(LABELS(e), ',') AS edge_label, ARRAY_TO_STRING(LABELS(n), ',') AS other_label,
       m IS SOURCE OF e AS outgoing, COUNT(*) AS edge_rows
GROUP BY edge_label, other_label, outgoing
ORDER BY edge_rows DESC
LIMIT 50
```

One row per edge table and direction: `outgoing` is true when the node is the edge's source. Then
follow the tables that matter with the recipes below. For a class, start at
`(c:Classes {fqcn: @fqcn})`; for a file, at `(f:Files {path: @path})`, renaming `m` throughout. Use an
unlabeled edge for one known start node only, never for a scan.

### F4. Words in summaries

```gql
GRAPH code_graph_a
MATCH (f:Files)
WHERE f.repo = @repo AND STRPOS(LOWER(f.summary), LOWER(@part)) > 0
RETURN f.path AS path, f.module AS module, SUBSTR(f.summary, 1, 300) AS summary_start
ORDER BY path
LIMIT 30
```

Summaries are Japanese prose from the wiki track, so search for Japanese words (`料金`) as well as
identifiers (`FeeCalculator`). `@part` is a plain word or phrase here, matched as written in any
case. For alternatives, use `REGEXP_CONTAINS(LOWER(f.summary), @part)` with an RE2 pattern in lower
case.
Directories: `(d:Directories)` filtered on `d.summary`, returning `d.name`, a base name (C5 reads a
directory by its path). Topics: `(t:Modules)` filtered on `t.summary`, returning `t.name`. No row at
all, while C28 lists every file, means the graph holds no wiki output for the repository (the wiki
track has not run, or no graph run has loaded it since): search names with F2 instead.

### F5. The function at a file and line, for stack frames

```gql
GRAPH code_graph_a
MATCH (f:Files {path: @path}), (m:Methods)
WHERE f.repo = @repo AND m.file_id = f.file_id AND m.start_line <= CAST(@line AS INT64)
  AND m.end_line >= CAST(@line AS INT64)
RETURN m.fqmn AS fqmn, m.member_kind AS member_kind, m.start_line AS start_line,
       m.end_line AS end_line, m.end_line - m.start_line AS span
ORDER BY span
LIMIT 1
```

The innermost function, method or lambda whose lines hold `@line` in the file `@path`: the code that a
stack frame names. Module-level code, and a line in a class body or a decorator, falls to the file's
`<module>` member (or to the function around it). `@line` is a 1-based line number passed as a
string. A frame from a container carries the image's absolute path: strip the image's source root
first, so that `@path` is repo-relative. A frame under `site-packages/` belongs to an installed
distribution, not to a file of the repository. With the repository name of a revision snapshot as
`@repo`, the answer is the code of that revision. Two definitions on one line tie: raise `LIMIT` to
see both. L6 then gives the LangGraph node that runs the function.

## Understand

### C1. Repositories and distributions in the graph

```gql
GRAPH code_graph_a
MATCH (f:Files)
RETURN f.repo AS repo, f.distribution AS distribution, COUNT(*) AS files
GROUP BY repo, distribution
ORDER BY repo, files DESC
LIMIT 200
```

Start here when you do not know the repository's name: every `@repo` in the other recipes is a `repo`
value, the name given at ingest (`--repo-name`, else the directory's name). This recipe has no `@repo`
filter, on purpose. Files outside every distribution's root belong to a unit named after the
repository, which shows as their `distribution`. A repository missing here was never ingested into
this database.

### C2. Methods of a class

```gql
GRAPH code_graph_a
MATCH (c:Classes {fqcn: @fqcn})-[:ClassDefinesMethod]->(m:Methods)
WHERE c.repo = @repo
RETURN m.qualname AS qualname, m.member_kind AS member_kind, m.signature AS signature,
       m.decorators AS decorators, m.start_line AS start_line
ORDER BY start_line
LIMIT 200
```

The members defined in the class body, with the functions and lambdas nested in them (`<locals>` in
`qualname`, or `member_kind = 'lambda'`). Inherited members are not listed: find the ancestors with C16
and run this for each. The class's own file and lines: F1 with `(c:Classes {fqcn: @fqcn})`.

### C3. Functions and top-level code of a Python module

```gql
GRAPH code_graph_a
MATCH (f:Files {module: @module})-[:FileDefinesClass]->(c:Classes {kind: 'module'})-[:ClassDefinesMethod]->(m:Methods)
WHERE f.repo = @repo
RETURN f.path AS path, m.qualname AS qualname, m.member_kind AS member_kind, m.signature AS signature,
       m.start_line AS start_line
ORDER BY path, start_line
LIMIT 200
```

A module's functions hang on its `<module>` pseudo-class, beside the pseudo-member `<module>`
(`module_body`) that stands for its top-level code. The module's classes:
`(f)-[:FileDefinesClass]->(c:Classes)` with `c.kind <> 'module'`. `path` tells apart two files that
share one module name.

### C4. Classes and members of a file, with lines

```gql
GRAPH code_graph_a
MATCH (f:Files {path: @path})-[:FileDefinesClass]->(c:Classes)
WHERE f.repo = @repo
OPTIONAL MATCH (c)-[:ClassDefinesMethod]->(m:Methods)
RETURN c.qualname AS class_qualname, c.kind AS class_kind, c.start_line AS class_line,
       m.qualname AS member_qualname, m.member_kind AS member_kind, m.start_line AS start_line,
       m.end_line AS end_line
ORDER BY class_line, start_line
LIMIT 300
```

An outline of the file: one row per member, and one row with an empty member for a class without
members. The `<module>` pseudo-class (line 1) holds the module-level functions and the top-level code.
Cite `@path:start_line`.

### C5. A directory by its path: summary and files

```gql
GRAPH code_graph_a
MATCH (d:Directories)-[:DirContainsFile]->(f:Files)
WHERE f.repo = @repo AND f.directory = @dir
RETURN d.name AS directory, d.summary AS summary, ARRAY_AGG(f.file_name) AS files
GROUP BY directory, summary
LIMIT 5
```

`@dir` is a repo-relative directory as written in `Files.directory` (`iryo-billing/src/iryo/billing`;
empty for the repository root). `Directories` have no path column, so the directory is reached through
the files it holds directly. A directory that holds only subdirectories has no `DirContainsFile` row:
reach what lies below it through the `Files.directory` values that start with `@dir` and a slash, or
filter `(d:Directories)` on `d.name` (base names repeat). `summary` is empty while the graph holds no
wiki output for the repository.

### C6. A file's imports

```gql
GRAPH code_graph_a
MATCH (a:Files {path: @path})-[e:FileImports]->(b:Files)
WHERE a.repo = @repo
RETURN b.path AS imported_path, e.import AS imported_module, e.resolution AS resolution
ORDER BY imported_path
LIMIT 200
```

Executed imports whose target is a file of this repository, one row per imported file. Imports of the
standard library and of third-party packages are not rows, nor are imports under
`if TYPE_CHECKING:`. Who imports this file: `(a:Files {path: @path})<-[e:FileImports]-(b:Files)`. By
module name: `(a:Files {module: @module})`. Imports of another repository's modules are `CrossRepoRef`
rows with kind `import` (C23, filtered from this repository outward).

### C7. Topics of a repository

```gql
GRAPH code_graph_a
MATCH (t:Modules)
WHERE t.repo = @repo
OPTIONAL MATCH (f:Files)-[:FileBelongsToModule]->(t)
RETURN t.name AS topic, COUNT(f.file_id) AS files
GROUP BY topic
ORDER BY files DESC
LIMIT 100
```

Topics come from the wiki track (Phase 4) and reach the graph with a graph run that loads its output;
their names and grain change from run to run, so take `@topic` from here, never from memory. A
topic's text is `t.summary` (Phase 5).

### C8. Files of a topic

```gql
GRAPH code_graph_a
MATCH (f:Files)-[:FileBelongsToModule]->(t:Modules {name: @topic})
WHERE t.repo = @repo
RETURN f.path AS path, f.module AS module, f.distribution AS distribution
ORDER BY path
LIMIT 200
```

A topic names its files by file name, and a file name that two files share is never guessed, so such
files are missing. Treat the list as a lower bound, and the topic as Gemini's grouping, not a fact of
the code.

### C9. Entry points

```gql
GRAPH code_graph_a
MATCH (m:Methods), (f:Files)
WHERE m.repo = @repo AND m.entry_points <> '[]' AND f.file_id = m.file_id
RETURN m.entry_points AS entry_points, m.fqmn AS fqmn, f.path AS path, m.start_line AS start_line
ORDER BY fqmn
LIMIT 100
```

Functions that a `[project.scripts]` or `[project.gui-scripts]` entry runs; `entry_points` is a JSON
array of the entry names. Programs started another way are not marked: look for files with
`origin = 'script'` and for modules named `__main__` or ending in `.__main__`
(`ENDS_WITH(f.module, '__main__')`).

## Calls

### C10. Callers, with the line of each call

```gql
GRAPH code_graph_a
MATCH (caller:Methods)-[e:MethodCalls]->(callee:Methods {fqmn: @fqmn}), (f:Files)
WHERE callee.repo = @repo AND f.file_id = caller.file_id
RETURN caller.fqmn AS caller_fqmn, caller.distribution AS caller_distribution, f.path AS path,
       e.call_line AS call_line, e.resolution AS resolution, e.site_kind AS site_kind
ORDER BY path, call_line
LIMIT 200
```

Certain callers inside the repository; `path:call_line` is the call site in the caller's file. One
row per calling function or method: `call_line` is its first call of the target, and its later calls
are not rows. A caller ending in `.<module>` is top-level code. Candidate callers: the same with
`-[p:PossiblyCalls]->`, returning `p.reason`, `p.candidate_count` and `caller.start_line` in place of
the call line, which `PossiblyCalls` does not record; report them apart. Callers in other
repositories: C22. Count first on a popular target (`RETURN COUNT(*) AS callers`).

### C11. Callees

```gql
GRAPH code_graph_a
MATCH (caller:Methods {fqmn: @fqmn})-[e:MethodCalls]->(callee:Methods), (f:Files)
WHERE caller.repo = @repo AND f.file_id = caller.file_id
RETURN callee.fqmn AS callee_fqmn, callee.distribution AS callee_distribution,
       e.resolution AS resolution, e.site_kind AS site_kind, f.path AS path, e.call_line AS call_line
ORDER BY call_line
LIMIT 200
```

What the code certainly calls inside the repository, one row per callee: `path:call_line` (in the
caller's file) is the first call of that callee, and later calls of the same callee are not rows.
Calls into the standard library, third-party packages and builtins, and calls decided at run time,
are never rows: their absence here says nothing about them. Calls into another repository:
`-[x:CrossRepoCalls]->`, returning `x.site_kind`; that edge has no line column, so the line of such a
call is not recorded. Candidates: C12.

### C12. Possible callees, with reasons

```gql
GRAPH code_graph_a
MATCH (caller:Methods {fqmn: @fqmn})-[p:PossiblyCalls]->(callee:Methods)
WHERE caller.repo = @repo
RETURN p.callee_name AS called_name, callee.fqmn AS candidate_fqmn,
       callee.distribution AS candidate_distribution, p.reason AS reason,
       p.candidate_count AS candidate_count
ORDER BY called_name, candidate_fqmn
LIMIT 200
```

Candidates for the calls the pipeline could not settle. Each row says the caller may call that
candidate; the rows under one `called_name` are alternatives of one call site, or of several sites
in that caller with the same name (rows are kept per caller and candidate, and `reason` and
`candidate_count` come from the first site). Weigh them by
`reason` (meanings in [schema.md](schema.md)) and by `candidate_count`. `override` candidates come with
a certain edge to the abstract method (C11). A call site with more candidates than
`POSSIBLY_CALLS_MAX_CANDIDATES` (default 5) has no rows. `PossiblyCalls` has no line column: cite the
caller's `path:start_line` (F1) and say that the line of the call site is not recorded. Possible
callers of a method: reverse the arrow.

### C13. Callers up to three hops

```gql
GRAPH code_graph_a
MATCH (target:Methods {fqmn: @fqmn})<-[:MethodCalls]-{1,3}(caller:Methods), (f:Files)
WHERE target.repo = @repo AND f.file_id = caller.file_id
RETURN DISTINCT caller.fqmn AS caller_fqmn, f.path AS path, caller.distribution AS caller_distribution
ORDER BY caller_distribution, caller_fqmn
LIMIT 200
```

The reach of a change along certain calls, with each caller's file. Candidates are not followed: add
them hop by hop with C12 reversed, and report them apart. Callers through a base type of an override
are not reached either (SKILL.md, Overrides). Callers in other repositories are not reached; C22 gives
their first hop. Count first with `RETURN COUNT(DISTINCT caller.method_id) AS callers`; each extra hop
multiplies the rows.

### C14. Methods that call into a distribution from other distributions

```gql
GRAPH code_graph_a
MATCH (caller:Methods)-[:MethodCalls]->(callee:Methods {distribution: @distribution})
WHERE callee.repo = @repo AND caller.distribution <> @distribution
RETURN DISTINCT caller.distribution AS caller_distribution, caller.fqmn AS caller_fqmn,
       callee.fqmn AS callee_fqmn
ORDER BY caller_distribution, caller_fqmn
LIMIT 200
```

Calls between distributions of one repository are ordinary `MethodCalls`; the `distribution` of each
end marks the boundary. All pairs of distributions at once: C20.

## Hierarchy

### C15. Subclasses up to five levels

```gql
GRAPH code_graph_a
MATCH (child:Classes)-[:ClassInherits]->{1,5}(base:Classes {fqcn: @fqcn})
WHERE base.repo = @repo
RETURN DISTINCT child.fqcn AS subclass_fqcn, child.kind AS kind, child.distribution AS distribution
ORDER BY subclass_fqcn
LIMIT 200
```

Subclasses in this repository, through certain base classes only: a base the pipeline could not
resolve (a conditional import, a duplicated package) leaves no edge, so a subclass can be missing.
Subclasses in other repositories are `CrossRepoRef` rows with kind `extends` into this class (C23).

### C16. Ancestors

```gql
GRAPH code_graph_a
MATCH (c:Classes {fqcn: @fqcn})-[:ClassInherits]->{1,5}(ancestor:Classes)
WHERE c.repo = @repo
RETURN DISTINCT ancestor.fqcn AS ancestor_fqcn, ancestor.kind AS kind,
       ancestor.distribution AS distribution
ORDER BY ancestor_fqcn
LIMIT 100
```

Ancestors inside this repository. Bases from the standard library or third-party packages are not
nodes; a base in another repository is a `CrossRepoRef` row with kind `extends` from this class. The
order of the bases (the MRO) is not stored: read the `class` statement in the file (F1 gives its
`path:start_line`).

### C17. Overrides of a method in subclasses

```gql
GRAPH code_graph_a
MATCH (base:Classes)-[:ClassDefinesMethod]->(m:Methods {fqmn: @fqmn})
WHERE m.repo = @repo
MATCH (sub:Classes)-[:ClassInherits]->{1,5}(base)
MATCH (sub)-[:ClassDefinesMethod]->(o:Methods)
WHERE o.qualname = CONCAT(sub.qualname, SUBSTR(m.qualname, LENGTH(base.qualname) + 1))
RETURN DISTINCT sub.fqcn AS subclass_fqcn, o.fqmn AS override_fqmn, o.member_kind AS member_kind,
       o.start_line AS start_line
ORDER BY subclass_fqcn
LIMIT 100
```

`@fqmn` is a member defined in a class body (`iryo.data.repository.Repository.save`, say). The recipe
finds the member of the same name defined in each subclass body, property accessors included
(`Cls.prop{get}` matches `Sub.prop{get}`). Which one a call runs depends on the receiver's runtime
class. Only for an abstract base method do call sites get `override` candidates (C12); a call through
the base type of a concrete method has an edge to the base method alone. So before changing an
override, run C10 on the base method as well.

## Dependencies

### C18. Files that depend on a file, up to three hops

```gql
GRAPH code_graph_a
MATCH (dep:Files)-[:FileDependsOn]->{1,3}(f:Files {path: @path})
WHERE f.repo = @repo
RETURN DISTINCT dep.path AS dependent_path, dep.module AS module, dep.distribution AS distribution
ORDER BY dependent_path
LIMIT 200
```

Files whose certain imports, calls or base classes reach the file, directly or through up to two more
files. Candidates and imports under `if TYPE_CHECKING:` are not followed, and files of other
repositories need C22 and C23. Count first on a widely used file.

### C19. File dependency cycles

```gql
GRAPH code_graph_a
MATCH (a:Files)-[:FileDependsOn]->{2,4}(b:Files)
WHERE a.repo = @repo AND b.file_id = a.file_id
RETURN DISTINCT a.path AS path_on_cycle
ORDER BY path_on_cycle
LIMIT 100
```

Files that lie on a cycle of two to four certain dependencies. `FileDependsOn` follows calls and base
classes as well as imports, so a cycle is not always an import cycle: check its files with C6. Raise
the upper bound on a small repository only, since every hop multiplies the walks. To ask about one
file, add `{path: @path}` to `a`.

### C20. Calls between distributions, counted

```gql
GRAPH code_graph_a
MATCH (caller:Methods)-[:MethodCalls]->(callee:Methods)
WHERE caller.repo = @repo AND caller.distribution <> callee.distribution
RETURN caller.distribution AS caller_distribution, callee.distribution AS callee_distribution,
       COUNT(*) AS method_pairs
GROUP BY caller_distribution, callee_distribution
ORDER BY method_pairs DESC
LIMIT 100
```

How the distributions of one repository use each other. `method_pairs` counts pairs of calling and
called methods, not call sites. The calls behind one row: C14 with `@distribution` set to
`callee_distribution`.

### C21. Methods of a distribution that several other distributions call

```gql
GRAPH code_graph_a
MATCH (caller:Methods)-[:MethodCalls]->(callee:Methods {distribution: @distribution}), (f:Files)
WHERE callee.repo = @repo AND caller.distribution <> @distribution AND f.file_id = callee.file_id
RETURN callee.fqmn AS callee_fqmn, f.path AS path, COUNT(DISTINCT caller.distribution) AS distributions,
       COUNT(*) AS callers
GROUP BY callee_fqmn, path
NEXT
FILTER distributions > 1
RETURN callee_fqmn, path, distributions, callers
ORDER BY distributions DESC, callers DESC
LIMIT 100
```

The shared surface of a distribution: what more than one other distribution of the repository calls,
the first thing to check before changing it. The recipe shows `NEXT` and `FILTER` in place of
`HAVING`. Calls from other repositories: C22.

### C22. Cross-repository calls into a repository

```gql
GRAPH code_graph_a
MATCH (caller:Methods)-[x:CrossRepoCalls]->(callee:Methods), (f:Files)
WHERE callee.repo = @repo AND f.file_id = caller.file_id
RETURN caller.repo AS caller_repo, caller.fqmn AS caller_fqmn, f.path AS caller_path,
       caller.start_line AS caller_line, callee.fqmn AS callee_fqmn, x.site_kind AS site_kind
ORDER BY caller_repo, caller_fqmn
LIMIT 200
```

Here `@repo` is the called repository: what breaks elsewhere when it changes. Rows exist only after
`crossref`, and a repository ingested without its peers has few or none. The edge has no line column:
`caller_path:caller_line` is where the calling function starts (line 1 for top-level code), and the
line of the call site is not recorded, so say so and find the call in that code. Calls from `@repo` into other repositories:
filter on `caller.repo = @repo` instead.

### C23. Cross-repository references into a repository

```gql
GRAPH code_graph_a
MATCH (src:Classes)-[r:CrossRepoRef]->(tgt:Classes)
WHERE tgt.repo = @repo
RETURN r.kind AS kind, src.repo AS source_repo, src.fqcn AS source_fqcn, tgt.fqcn AS target_fqcn
ORDER BY kind, source_repo, source_fqcn
LIMIT 200
```

Imports, base classes and constructor calls (`new`) from other repositories into `@repo`, here the
referenced repository. An `import` row comes from the importing file's `<module>` pseudo-class and
goes to the imported module's `<module>` pseudo-class or to the imported class; a `new` row comes from
the class whose code makes the call. The rows have no line column: cite the source class's
`path:start_line` (F1) and say that the line of the site is not recorded. From `@repo` outward: filter
on `src.repo = @repo` instead.

### C24. Cross-repository coupling by repository pair and kind

```gql
GRAPH code_graph_a
MATCH (:Classes)-[r:CrossRepoRef]->(:Classes)
RETURN r.source_repo AS source_repo, r.target_repo AS target_repo, r.kind AS kind, COUNT(*) AS refs
GROUP BY source_repo, target_repo, kind
ORDER BY refs DESC
LIMIT 100
```

The coupling of the whole graph, so no `@repo` filter. Calls per pair: the same over
`(:Methods)-[x:CrossRepoCalls]->(:Methods)` with `x.source_repo` and `x.target_repo`. No row at all:
`crossref` has not run, or the repositories were ingested without their peers.

## Verify

### C25. Certain calls per resolution and site kind

```gql
GRAPH code_graph_a
MATCH (caller:Methods)-[e:MethodCalls]->(callee:Methods)
WHERE caller.repo = @repo
RETURN e.resolution AS resolution, e.site_kind AS site_kind, COUNT(*) AS edge_rows
GROUP BY resolution, site_kind
ORDER BY edge_rows DESC
LIMIT 100
```

How the certain calls were proven; meanings in [schema.md](schema.md). Many `import-table` rows mean
pyright could not run for part of the repository, so fewer calls were settled there. The rows of one
kind: add `STARTS_WITH(e.resolution, 'convention:')` or `e.site_kind <> 'call'` to the `WHERE` and
return `caller.fqmn` and `callee.fqmn` under their own aliases. Base classes and imports: the same over
`ClassInherits` and `FileImports`, grouped by `resolution` alone (they have no `site_kind`).

### C26. Candidates per reason

```gql
GRAPH code_graph_a
MATCH (caller:Methods)-[p:PossiblyCalls]->(:Methods)
WHERE caller.repo = @repo
RETURN p.reason AS reason, COUNT(*) AS candidate_rows, COUNT(DISTINCT caller.method_id) AS callers
GROUP BY reason
ORDER BY candidate_rows DESC
LIMIT 20
```

Where the graph is unsure, and why; reasons in [schema.md](schema.md). Call sites over the candidate
cap left no rows and do not show here.

### C27. The most-called methods

```gql
GRAPH code_graph_a
MATCH (:Methods)-[:MethodCalls]->(callee:Methods), (f:Files)
WHERE callee.repo = @repo AND f.file_id = callee.file_id
RETURN callee.fqmn AS callee_fqmn, f.path AS path, COUNT(*) AS callers
GROUP BY callee_fqmn, path
ORDER BY callers DESC
LIMIT 30
```

`callers` counts the calling functions and methods (one row per pair) over certain calls only. A
constructor counts on its `__init__` only where a certain `__init__` runs.

### C28. Files without a summary

```gql
GRAPH code_graph_a
MATCH (f:Files)
WHERE f.repo = @repo AND (f.summary IS NULL OR f.summary = '')
RETURN f.path AS path, f.distribution AS distribution
ORDER BY path
LIMIT 200
```

Count first (`RETURN COUNT(*) AS files`). When every file of the repository is listed, the graph holds
no wiki output for it (the wiki track has not run, or no graph run has loaded it since): there are no
summaries and no topics, and F4 has nothing to search. Empty files such as a bare `__init__.py` never
get a summary. Other files listed: their Phase 2 summary failed, or they were added after the wiki
run.

## Framework layer

Phase 1.7 reads the facts that the code writes as literals: LangGraph graphs, nodes, edges and state
keys, FastAPI routes, Cloud Tasks targets, and the external resources code names (Firestore
collections, Langfuse prompts, Agent Search resources, Cloud Tasks queues, environment variables). A
node's `name` is the LangGraph node name and the Langfuse span name; its `path` puts the path of the
node that runs its graph in front (`brain/retrieve`). What the code does not write as a literal (a
node added in a loop, a URL built at run time) is counted by the pipeline and never written, so here
too no row proves nothing. These tables add no `MethodCalls`.

### L1. Graphs, their nodes and the functions they run

```gql
GRAPH code_graph_a
MATCH (g:LgGraphs)-[:LgGraphHasNode]->(n:LgNodes), (f:Files)
WHERE g.repo = @repo AND f.file_id = g.file_id
OPTIONAL MATCH (n)-[r:LgNodeRuns]->(m:Methods)
RETURN f.path AS path, g.name AS graph_name, n.path AS node_path, n.kind AS node_kind,
       r.role AS role, m.fqmn AS fqmn
ORDER BY path, graph_name, node_path, role
LIMIT 300
```

One row per node and function: `action` is the function the node runs, `router` a function that
picks the next node after it. A `subgraph` node runs a graph instead (L5); `start` and `end` are the
`__start__` and `__end__` pseudo nodes. A `function` node without a function row has an action the
pipeline could not resolve. `path:line` of a function: F1 with `@fqmn`.

### L2. Where a node routes, with branch and router

```gql
GRAPH code_graph_a
MATCH (a:LgNodes {path: @node})-[e:LgEdges]->(b:LgNodes)
WHERE a.repo = @repo
RETURN a.path AS from_node, b.path AS to_node, e.kind AS edge_kind, e.branch AS branch,
       e.router AS router, e.line AS line
ORDER BY edge_kind, branch, to_node
LIMIT 100
```

The edges that leave the node. A `conditional` edge has its `branch` (the `path_map` key, else the
router's return value) and its `router` (an `fqmn`, empty when the router did not resolve); a
`static` edge has neither. `line` is in the file that builds the graph (L1). Edges into the node:
reverse the arrow. A `path` repeats when two graphs share node names; L1 tells them apart.

### L3. Nodes that write a state key

```gql
GRAPH code_graph_a
MATCH (n:LgNodes)-[w:LgNodeWritesKey]->(k:LgStateKeys {name: @key}),
      (n)-[:LgNodeRuns {role: 'action'}]->(m:Methods), (f:Files)
WHERE k.repo = @repo AND f.file_id = m.file_id
RETURN n.path AS node_path, k.schema_class AS schema_class, m.fqmn AS fqmn, f.path AS path,
       w.line AS line
ORDER BY node_path
LIMIT 100
```

A write is a literal key of a dict that the node's function returns; `path:line` is in that
function's file. A key reached another way (a dict built elsewhere, a `**spread`) is not recorded.
`schema_class` tells apart two state schemas with a key of the same name.

### L4. Nodes that read a state key

```gql
GRAPH code_graph_a
MATCH (n:LgNodes)-[rd:LgNodeReadsKey]->(k:LgStateKeys {name: @key}),
      (n)-[:LgNodeRuns {role: 'action'}]->(m:Methods), (f:Files)
WHERE k.repo = @repo AND f.file_id = m.file_id
RETURN n.path AS node_path, k.schema_class AS schema_class, m.fqmn AS fqmn, f.path AS path,
       rd.line AS line
ORDER BY node_path
LIMIT 100
```

A read is `state["k"]` or `state.get("k")` in the node function's own body; `line` is the first
read. Reads inside nested functions are not recorded.

### L5. Nodes that run another graph

```gql
GRAPH code_graph_a
MATCH (p:LgGraphs)-[:LgGraphHasNode]->(n:LgNodes)-[:LgNodeInvokesGraph]->(s:LgGraphs)
WHERE n.repo = @repo
RETURN p.name AS parent_graph, n.path AS node_path, n.kind AS node_kind, s.name AS subgraph,
       s.holder AS subgraph_holder
ORDER BY parent_graph, node_path
LIMIT 100
```

A `subgraph` node is a compiled graph itself; a `function` node runs the graph from its own body
(`invoke`, `stream`, `batch`). The subgraph's nodes carry that node's path in front of their names
(L1), which is how their Langfuse spans nest.

### L6. The node that runs a function, for stack frames

```gql
GRAPH code_graph_a
MATCH (g:LgGraphs)-[:LgGraphHasNode]->(n:LgNodes)-[r:LgNodeRuns]->(m:Methods {fqmn: @fqmn})
WHERE m.repo = @repo
RETURN m.fqmn AS fqmn, r.role AS role, n.name AS node_name, n.path AS node_path,
       g.name AS graph_name
ORDER BY node_path
LIMIT 20
```

From a frame's function (F5) to its node: `node_name` is the Langfuse span name, `node_path` the
place of the node under the nodes that run its graph. No row: the function is no node's action or
router. For a helper that a node function calls, walk up its callers first (C13), then run this
recipe for each caller.

### L7. Cloud Tasks enqueuers, their routes and handlers

```gql
GRAPH code_graph_a
MATCH (src:Methods)-[q:MethodEnqueuesTo]->(r:ApiRoutes), (f:Files)
WHERE src.repo = @repo AND f.file_id = src.file_id
OPTIONAL MATCH (r)-[:RouteHandledBy]->(h:Methods)
RETURN src.fqmn AS enqueuer, f.path AS path, q.call_line AS call_line, q.queue AS queue,
       q.http_method AS http_method, q.url_path AS url_path, r.distribution AS distribution,
       r.app AS app, h.fqmn AS handler
ORDER BY enqueuer
LIMIT 100
```

One path per task: the code that calls `create_task` (`path:call_line`), the route that receives the
task in another service (`distribution`), and the handler that runs it. Only a task whose method and
URL path are literal and match exactly one route of the repository has a row; a URL built at run time
or a path served by two apps is counted, never edged. `queue` is empty when the queue id is not
literal.

### L8. The code that uses a resource

```gql
GRAPH code_graph_a
MATCH (m:Methods)-[u:MethodUsesResource]->(r:Resources {kind: @kind, name: @resource}), (f:Files)
WHERE r.repo = @repo AND f.file_id = m.file_id
RETURN m.fqmn AS fqmn, u.api AS api, f.path AS path, u.call_line AS call_line
ORDER BY path, call_line
LIMIT 200
```

`@resource` is the name as stored, with `*` for each part that is not literal
(`conversations/*/messages`); list a kind's names with `MATCH (r:Resources {kind: @kind})`. A
Firestore name is the path of the deepest collection a chain names, and a chain that starts from a
helper's result starts below an unknown document (`*/*/events`). Kinds and `api` values:
[schema.md](schema.md).

## History layer

`python -m graph_generator history` writes git's first-parent history of a repository: one `Commits`
row per commit, and one `PullRequests` row per pull request number that a commit subject names
(`Merge pull request #N from ...`, or `(#N)` at its end). `Commits.repo` is the base repository
(`@base_repo`); the code a commit changed is in snapshot repositories `<repo>@<sha12>`, and
`Commits.snapshot` names the commit's own snapshot once it is complete. Only a commit with a complete
snapshot has `CommitModifies*` edges: into its snapshot, and into its parent's for code it deleted. A
changed line counts for the innermost function or method that holds it, else for the class body
around it, else for the file's `<module>` member; `change` tells `added`, `modified` and `deleted`
apart. `@sha` takes the full SHA or its first 12 characters, the form deploy labels and logs often
show.

With a GitHub token, `history` also reads the GitHub API: its pull requests replace those read from
git (`source = 'github'`, with author, state and description), the repository's `Issues` are added,
and `PullRequestClosesIssue` links a pull request to the issues its closing keywords name. `Incidents`
and their edges `IncidentCausedBy`, `IncidentFixedBy` and `IncidentInvolves` come from an outside tool,
never from the pipeline, so H7 to H9 return rows only where such a tool records incidents. One model
registered in the database, `HistoryEmbedding`, embeds `PullRequests`, `Issues` and `Incidents`.

### H1. The snapshot to read for a deployed commit

```sql
SELECT c.snapshot AS snapshot, c.sha AS sha, c.position AS position
FROM Commits c
WHERE c.repo = @base_repo AND c.snapshot <> ''
  AND c.position <= (SELECT d.position FROM Commits d
                     WHERE d.repo = @base_repo AND STARTS_WITH(d.sha, @sha)
                     ORDER BY d.position DESC LIMIT 1)
ORDER BY c.position DESC
LIMIT 1
```

Plain SQL, not GQL. The row names the commit's own snapshot when it is complete, else the nearest
complete snapshot of a first-parent ancestor (the commit's own is still being built, or its build
failed); `sha` says which commit's code it holds. Use `snapshot` as `@repo` in the other recipes:
F5 for the function at a stack frame's line, L1 to L8 for the framework layer. No row: the SHA is not
on the walked history (a commit of another branch, or one older than the walk's `--max-commits`), or
no commit at or before it has a complete snapshot. Positions count along one branch, so walk one
branch per base repository.

### H2. Functions a commit changed

```gql
GRAPH code_graph_a
MATCH (c:Commits)-[e:CommitModifiesMethod]->(m:Methods), (f:Files)
WHERE c.repo = @base_repo AND STARTS_WITH(c.sha, @sha) AND f.file_id = m.file_id
RETURN m.repo AS snapshot, m.fqmn AS fqmn, m.member_kind AS member_kind, f.path AS path,
       m.start_line AS start_line, m.end_line AS end_line, e.change AS change,
       e.lines_added AS lines_added, e.lines_deleted AS lines_deleted
ORDER BY path, start_line
LIMIT 200
```

Cite `path:start_line` in `snapshot`, the commit's own snapshot. A `deleted` function is a node of the
parent's snapshot, with the lines it had there. A `<module>` row (`member_kind = 'module_body'`) stands
for module-level lines. No row while the commit's `Commits.snapshot` is empty: its snapshot is not
complete yet. H1 then gives the nearest one, and `Commits.files` lists the paths the commit changed.

### H3. Classes a commit changed outside their methods

```gql
GRAPH code_graph_a
MATCH (c:Commits)-[e:CommitModifiesClass]->(k:Classes), (f:Files)
WHERE c.repo = @base_repo AND STARTS_WITH(c.sha, @sha) AND f.file_id = k.file_id
RETURN k.repo AS snapshot, k.fqcn AS fqcn, k.kind AS class_kind, f.path AS path,
       k.start_line AS start_line, e.change AS change, e.lines_added AS lines_added,
       e.lines_deleted AS lines_deleted
ORDER BY path, start_line
LIMIT 200
```

Lines of a class body outside every method of the class, such as class attributes and field
declarations. A line inside a method counts for the method (H2), not for its class.

### H4. Files a commit changed

```gql
GRAPH code_graph_a
MATCH (c:Commits)-[e:CommitModifiesFile]->(f:Files)
WHERE c.repo = @base_repo AND STARTS_WITH(c.sha, @sha)
RETURN f.repo AS snapshot, f.path AS path, e.lines_added AS lines_added,
       e.lines_deleted AS lines_deleted
ORDER BY path
LIMIT 500
```

Only files that a snapshot holds have rows: `.py` files. Every path the commit changed, of any kind,
is in `Commits.files`, a JSON array in a string; return `c.files` from a `(c:Commits)` match on the
same `repo` and `sha`.

### H5. Commits that changed a function, across snapshots

```gql
GRAPH code_graph_a
MATCH (c:Commits)-[e:CommitModifiesMethod]->(m:Methods {fqmn: @fqmn})
WHERE c.repo = @base_repo
OPTIONAL MATCH (c)-[:CommitInPullRequest]->(p:PullRequests)
RETURN c.short_sha AS short_sha, c.committed_at AS committed_at, c.author AS author,
       c.subject AS subject, e.change AS change, e.lines_added AS lines_added,
       e.lines_deleted AS lines_deleted, m.repo AS snapshot, p.number AS pr_number,
       p.title AS pr_title, p.url AS pr_url
ORDER BY committed_at DESC
LIMIT 50
```

Every snapshot holds its own node of the function, so this matches `fqmn` across the base
repository's snapshots, newest commit first. Only commits with a complete snapshot appear. A function
that was renamed or moved to another module has another `fqmn`: look for the old one too. The pull
request columns are empty when no pull request is linked: the subject names none, and the GitHub API
named no merged pull request for the commit. `pr_url` is also empty when the repository is not on
GitHub.

### H6. Issues a pull request closes

```gql
GRAPH code_graph_a
MATCH (p:PullRequests)-[:PullRequestClosesIssue]->(i:Issues)
WHERE p.repo = @base_repo AND p.number = CAST(@pr AS INT64)
RETURN i.number AS issue_number, i.title AS issue_title, i.state AS issue_state,
       i.closed_at AS closed_at, i.url AS issue_url
ORDER BY issue_number
LIMIT 50
```

The closing keywords (`Fixes #N`, `closes: #N`, ...) in the pull request's description or in the
messages of its commits name the issues; only issues that the GitHub API listed have a row. No row:
the pull request names none, or `history` ran without a GitHub token.

### H7. Past incidents similar to a text, with their fix

```sql
SELECT i.incident_key AS incident_key, i.title AS title, i.issue_url AS issue_url, i.root_cause AS root_cause,
       p.url AS fix_pr_url, COSINE_DISTANCE(i.embedding, q.qv) AS distance
FROM Incidents i
CROSS JOIN (SELECT embeddings.values AS qv FROM ML.PREDICT(MODEL HistoryEmbedding,
            (SELECT @text AS content, 'RETRIEVAL_QUERY' AS task_type))) q
LEFT JOIN IncidentFixedBy f ON f.incident_id = i.incident_id
LEFT JOIN PullRequests p ON p.pr_id = f.pr_id
WHERE i.repo = @base_repo AND i.embedding IS NOT NULL
ORDER BY distance
LIMIT 5
```

Plain SQL, not GQL. `ML.PREDICT` embeds `@text` with the same model that embedded the incidents, as a
query (`RETRIEVAL_QUERY`); the closest incidents come first, with a smaller `distance`. Compare
distances within one answer only; there is no fixed threshold. An incident with two fixes appears
twice. `fix_pr_url` is empty while no fix is recorded. The same form finds similar pull requests or
issues: `PullRequests` and `Issues` carry the same kind of `embedding`, of their title and body.

### H8. An incident's cause and fix

```gql
GRAPH code_graph_a
MATCH (i:Incidents {incident_key: @incident})
WHERE i.repo = @base_repo
OPTIONAL MATCH (i)-[cb:IncidentCausedBy]->(c:Commits)
OPTIONAL MATCH (i)-[:IncidentFixedBy]->(p:PullRequests)
RETURN i.title AS title, i.status AS status, i.root_cause AS root_cause, i.sha AS failing_sha,
       i.lg_node AS lg_node, i.issue_url AS issue_url, c.short_sha AS cause_sha,
       c.subject AS cause_subject, cb.confidence AS confidence, p.number AS fix_pr,
       p.title AS fix_title, p.url AS fix_url
ORDER BY cause_sha, fix_pr
LIMIT 20
```

`confidence` (0 to 100) is the writer's own. The cause and fix columns are empty while none is
recorded. To read the code of the failing commit, give `failing_sha` to H1 as `@sha`; `lg_node` is an
`LgNodes.path`, the `@node` of L2.

### H9. Past incidents that involved a function, across snapshots

```gql
GRAPH code_graph_a
MATCH (i:Incidents)-[v:IncidentInvolves]->(m:Methods {fqmn: @fqmn})
WHERE i.repo = @base_repo
OPTIONAL MATCH (i)-[:IncidentFixedBy]->(p:PullRequests)
RETURN i.incident_key AS incident_key, i.title AS title, i.status AS status,
       i.started_at AS started_at, v.role AS role, m.repo AS snapshot,
       i.root_cause AS root_cause, p.url AS fix_pr_url
ORDER BY started_at DESC
LIMIT 50
```

`IncidentInvolves` points into a snapshot, so this matches `fqmn` across the base repository's
snapshots, newest incident first. `role` tells `cause` from `symptom`. A function that was renamed or moved has
another `fqmn`: look for the old one too.
