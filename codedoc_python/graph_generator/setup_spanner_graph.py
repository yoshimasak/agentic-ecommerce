"""
Setup script for Spanner Graph infrastructure.

Creates (or idempotently migrates):
- Spanner Enterprise instance
- Database with node + edge tables + one property graph
- Property graph: config.GRAPH_NAME (default code_graph_a)
- Model HistoryEmbedding: the Vertex AI embedding model that the history layer and its
  readers call through ML.PREDICT (config.HISTORY_EMBED_MODEL at config.EMBED_LOCATION)

The schema is declared once in SCHEMA_SPEC and everything (CREATE TABLE DDL,
the property-graph definition, the pipeline's insert column lists, the
idempotent ALTER migration for existing databases, and the deletes of
`forget_repo`) is derived from it — so the DDL and the Phase 8/9 writes can
never drift apart.

Usage:
    python -m graph_generator setup spanner              # 通常はこちら
    python -m graph_generator.setup_spanner_graph [--project PROJECT] [--region REGION]
    python -m graph_generator.setup_spanner_graph --skip-instance   # skip instance creation
    python -m graph_generator.setup_spanner_graph --migrate          # add missing tables/columns only
    python -m graph_generator.setup_spanner_graph --verify|--destroy
"""

import argparse

from google.cloud import spanner
from google.api_core import exceptions as gax_exceptions

from . import config

PROJECT_ID = config.GCP_PROJECT
INSTANCE_ID = config.SPANNER_INSTANCE
DATABASE_ID = config.SPANNER_DATABASE

REGION = "asia-northeast1"
HISTORY_MODEL = "HistoryEmbedding"


# ===================================================================
# Schema specification (single source of truth)
# ===================================================================
#
# Column type shorthands: "str" → STRING(MAX), "int" → INT64,
# "vec" → ARRAY<FLOAT64> (embeddings; written in Phase 10, not Phase 8).
# JSON payloads (DbTables.columns etc.) are stored as STRING(MAX).

_TYPE_SQL = {"str": "STRING(MAX)", "int": "INT64", "vec": "ARRAY<FLOAT64>"}

# Node tables: name → (pk, [(column, type), ...]). Every node table also gets an
# `embedding` vector column. Phase 10 embeds Files/Classes/Modules; the model
# HistoryEmbedding embeds PullRequests/Issues (history) and Incidents (their writer).
# `Modules` are functional topics; the Python module name is Files.module.
NODE_SPEC: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "Files": ("file_id", [
        ("file_id", "str"), ("file_name", "str"), ("extension", "str"),
        ("directory", "str"), ("path", "str"), ("origin", "str"),
        ("module", "str"), ("distribution", "str"),
        ("summary", "str"), ("repo", "str"), ("embedding", "vec"),
    ]),
    "Classes": ("class_id", [
        ("class_id", "str"), ("name", "str"), ("qualname", "str"),
        ("module", "str"), ("fqcn", "str"), ("file_id", "str"), ("kind", "str"),
        ("decorators", "str"), ("metaclass", "str"),
        ("start_line", "int"), ("end_line", "int"), ("origin", "str"),
        ("distribution", "str"), ("summary", "str"), ("repo", "str"), ("embedding", "vec"),
    ]),
    "Methods": ("method_id", [
        ("method_id", "str"), ("name", "str"), ("class_id", "str"),
        ("file_id", "str"), ("qualname", "str"), ("fqmn", "str"), ("signature", "str"),
        ("member_kind", "str"), ("decorators", "str"), ("return_type", "str"),
        ("start_line", "int"), ("end_line", "int"), ("origin", "str"),
        ("distribution", "str"), ("entry_points", "str"),
        ("summary", "str"), ("repo", "str"), ("embedding", "vec"),
    ]),
    "Modules": ("module_id", [
        ("module_id", "str"), ("name", "str"), ("summary", "str"),
        ("repo", "str"), ("embedding", "vec"),
    ]),
    "Directories": ("dir_id", [
        ("dir_id", "str"), ("name", "str"), ("summary", "str"),
        ("repo", "str"), ("embedding", "vec"),
    ]),
    # Framework layer (Phase 1.7, py_frameworks): only facts that are literal in the code.
    "LgGraphs": ("graph_id", [
        ("graph_id", "str"), ("name", "str"), ("holder", "str"), ("state_schema", "str"),
        ("file_id", "str"), ("line", "int"), ("repo", "str"), ("embedding", "vec"),
    ]),
    "LgNodes": ("lg_node_id", [
        ("lg_node_id", "str"), ("name", "str"), ("path", "str"), ("kind", "str"),
        ("graph_id", "str"), ("file_id", "str"), ("line", "int"), ("repo", "str"),
        ("embedding", "vec"),
    ]),
    "LgStateKeys": ("state_key_id", [
        ("state_key_id", "str"), ("name", "str"), ("schema_class", "str"), ("type", "str"),
        ("reducer", "str"), ("file_id", "str"), ("repo", "str"), ("embedding", "vec"),
    ]),
    "ApiRoutes": ("route_id", [
        ("route_id", "str"), ("method", "str"), ("path", "str"), ("app", "str"),
        ("file_id", "str"), ("line", "int"), ("distribution", "str"), ("repo", "str"),
        ("embedding", "vec"),
    ]),
    "Resources": ("resource_id", [
        ("resource_id", "str"), ("kind", "str"), ("name", "str"), ("repo", "str"),
        ("embedding", "vec"),
    ]),
    # History layer, written by `history` from git (graph_generator.history). `repo` is the
    # base repository; the code nodes a commit changed are in its snapshot `<repo>@<sha12>`.
    "Commits": ("commit_id", [
        ("commit_id", "str"), ("sha", "str"), ("short_sha", "str"), ("parent_sha", "str"),
        ("position", "int"), ("author", "str"), ("committed_at", "str"), ("subject", "str"),
        ("message", "str"), ("files", "str"), ("pr_number", "int"), ("snapshot", "str"),
        ("repo", "str"), ("embedding", "vec"),
    ]),
    "PullRequests": ("pr_id", [
        ("pr_id", "str"), ("number", "int"), ("title", "str"), ("state", "str"),
        ("author", "str"), ("merged_at", "str"), ("merge_sha", "str"), ("url", "str"),
        ("body", "str"), ("source", "str"), ("repo", "str"), ("embedding", "vec"),
    ]),
    "Issues": ("issue_id", [
        ("issue_id", "str"), ("number", "int"), ("title", "str"), ("state", "str"),
        ("labels", "str"), ("created_at", "str"), ("closed_at", "str"), ("url", "str"),
        ("body", "str"), ("repo", "str"), ("embedding", "vec"),
    ]),
    "Incidents": ("incident_id", [
        ("incident_id", "str"), ("incident_key", "str"), ("title", "str"), ("summary", "str"),
        ("root_cause", "str"), ("status", "str"), ("started_at", "str"), ("resolved_at", "str"),
        ("issue_number", "int"), ("issue_url", "str"), ("revision", "str"), ("sha", "str"),
        ("lg_node", "str"), ("error_signature", "str"), ("repo", "str"), ("embedding", "vec"),
    ]),
}

# Edge tables: name → (pk, [(column, type)...], (src_col, src_table), (dst_col, dst_table)).
EDGE_SPEC: dict[str, tuple[str, list[tuple[str, str]], tuple[str, str], tuple[str, str]]] = {
    "FileImports": ("edge_id", [
        ("edge_id", "str"), ("source_file", "str"), ("target", "str"),
        ("import", "str"), ("resolution", "str"),
    ], ("source_file", "Files"), ("target", "Files")),
    "FileDependsOn": ("edge_id", [
        ("edge_id", "str"), ("source_file", "str"), ("target_file", "str"),
        ("resolution", "str"),
    ], ("source_file", "Files"), ("target_file", "Files")),
    "ClassInherits": ("edge_id", [
        ("edge_id", "str"), ("child_class", "str"), ("parent_class", "str"),
        ("kind", "str"), ("resolution", "str"),
    ], ("child_class", "Classes"), ("parent_class", "Classes")),
    "MethodCalls": ("edge_id", [
        ("edge_id", "str"), ("caller_method", "str"), ("callee_method", "str"),
        ("callee_name", "str"), ("resolution", "str"), ("site_kind", "str"),
        ("call_line", "int"),
    ], ("caller_method", "Methods"), ("callee_method", "Methods")),
    "PossiblyCalls": ("edge_id", [
        ("edge_id", "str"), ("caller_method", "str"), ("callee_method", "str"),
        ("callee_name", "str"), ("reason", "str"), ("candidate_count", "int"),
    ], ("caller_method", "Methods"), ("callee_method", "Methods")),
    "FileDefinesClass": ("edge_id", [
        ("edge_id", "str"), ("file_id", "str"), ("class_id", "str"),
    ], ("file_id", "Files"), ("class_id", "Classes")),
    "ClassDefinesMethod": ("edge_id", [
        ("edge_id", "str"), ("class_id", "str"), ("method_id", "str"),
    ], ("class_id", "Classes"), ("method_id", "Methods")),
    "FileBelongsToModule": ("edge_id", [
        ("edge_id", "str"), ("file_id", "str"), ("module_id", "str"),
    ], ("file_id", "Files"), ("module_id", "Modules")),
    "DirContainsFile": ("edge_id", [
        ("edge_id", "str"), ("dir_id", "str"), ("file_id", "str"),
    ], ("dir_id", "Directories"), ("file_id", "Files")),
    # Cross-repo layer, written by `crossref` (not the per-repo graph track).
    # Endpoints are nodes in different repos.
    "CrossRepoRef": ("edge_id", [
        ("edge_id", "str"), ("source_class", "str"), ("target_class", "str"),
        ("source_repo", "str"), ("target_repo", "str"), ("symbol", "str"),
        ("kind", "str"),
    ], ("source_class", "Classes"), ("target_class", "Classes")),
    "CrossRepoCalls": ("edge_id", [
        ("edge_id", "str"), ("caller_method", "str"), ("callee_method", "str"),
        ("source_repo", "str"), ("target_repo", "str"), ("symbol", "str"),
        ("site_kind", "str"),
    ], ("caller_method", "Methods"), ("callee_method", "Methods")),
    # Framework layer (Phase 1.7), written by Phase 9 from data.frameworks.
    "LgGraphHasNode": ("edge_id", [
        ("edge_id", "str"), ("graph_id", "str"), ("lg_node_id", "str"),
    ], ("graph_id", "LgGraphs"), ("lg_node_id", "LgNodes")),
    "LgEdges": ("edge_id", [
        ("edge_id", "str"), ("source_node", "str"), ("target_node", "str"), ("kind", "str"),
        ("branch", "str"), ("router", "str"), ("line", "int"),
    ], ("source_node", "LgNodes"), ("target_node", "LgNodes")),
    "LgNodeRuns": ("edge_id", [
        ("edge_id", "str"), ("lg_node_id", "str"), ("method_id", "str"), ("role", "str"),
    ], ("lg_node_id", "LgNodes"), ("method_id", "Methods")),
    "LgNodeInvokesGraph": ("edge_id", [
        ("edge_id", "str"), ("lg_node_id", "str"), ("graph_id", "str"),
    ], ("lg_node_id", "LgNodes"), ("graph_id", "LgGraphs")),
    "LgNodeReadsKey": ("edge_id", [
        ("edge_id", "str"), ("lg_node_id", "str"), ("state_key_id", "str"), ("line", "int"),
    ], ("lg_node_id", "LgNodes"), ("state_key_id", "LgStateKeys")),
    "LgNodeWritesKey": ("edge_id", [
        ("edge_id", "str"), ("lg_node_id", "str"), ("state_key_id", "str"), ("line", "int"),
    ], ("lg_node_id", "LgNodes"), ("state_key_id", "LgStateKeys")),
    "RouteHandledBy": ("edge_id", [
        ("edge_id", "str"), ("route_id", "str"), ("method_id", "str"),
    ], ("route_id", "ApiRoutes"), ("method_id", "Methods")),
    "MethodEnqueuesTo": ("edge_id", [
        ("edge_id", "str"), ("method_id", "str"), ("route_id", "str"),
        ("http_method", "str"), ("url_path", "str"), ("queue", "str"), ("call_line", "int"),
    ], ("method_id", "Methods"), ("route_id", "ApiRoutes")),
    "MethodUsesResource": ("edge_id", [
        ("edge_id", "str"), ("method_id", "str"), ("resource_id", "str"), ("api", "str"),
        ("call_line", "int"),
    ], ("method_id", "Methods"), ("resource_id", "Resources")),
    # History layer, written by `history`: from a base repository's commit into the snapshot
    # of that commit (or of its parent, for code the commit deleted).
    "CommitModifiesFile": ("edge_id", [
        ("edge_id", "str"), ("commit_id", "str"), ("file_id", "str"),
        ("lines_added", "int"), ("lines_deleted", "int"),
    ], ("commit_id", "Commits"), ("file_id", "Files")),
    "CommitModifiesClass": ("edge_id", [
        ("edge_id", "str"), ("commit_id", "str"), ("class_id", "str"), ("change", "str"),
        ("lines_added", "int"), ("lines_deleted", "int"),
    ], ("commit_id", "Commits"), ("class_id", "Classes")),
    "CommitModifiesMethod": ("edge_id", [
        ("edge_id", "str"), ("commit_id", "str"), ("method_id", "str"), ("change", "str"),
        ("lines_added", "int"), ("lines_deleted", "int"),
    ], ("commit_id", "Commits"), ("method_id", "Methods")),
    "CommitInPullRequest": ("edge_id", [
        ("edge_id", "str"), ("commit_id", "str"), ("pr_id", "str"),
    ], ("commit_id", "Commits"), ("pr_id", "PullRequests")),
    "PullRequestClosesIssue": ("edge_id", [
        ("edge_id", "str"), ("pr_id", "str"), ("issue_id", "str"),
    ], ("pr_id", "PullRequests"), ("issue_id", "Issues")),
    "IncidentCausedBy": ("edge_id", [
        ("edge_id", "str"), ("incident_id", "str"), ("commit_id", "str"), ("confidence", "int"),
    ], ("incident_id", "Incidents"), ("commit_id", "Commits")),
    "IncidentFixedBy": ("edge_id", [
        ("edge_id", "str"), ("incident_id", "str"), ("pr_id", "str"),
    ], ("incident_id", "Incidents"), ("pr_id", "PullRequests")),
    "IncidentInvolves": ("edge_id", [
        ("edge_id", "str"), ("incident_id", "str"), ("method_id", "str"), ("role", "str"),
    ], ("incident_id", "Incidents"), ("method_id", "Methods")),
}

NODE_TABLES = list(NODE_SPEC)
EDGE_TABLES = list(EDGE_SPEC)


def write_columns(table: str) -> list[str]:
    """Column names Phase 8/9 write for a table (embedding excluded — it is
    populated separately in Phase 10). This is what the pipeline imports so
    its inserts always match the DDL."""
    if table in NODE_SPEC:
        cols = NODE_SPEC[table][1]
    else:
        cols = EDGE_SPEC[table][1]
    return [c for c, _t in cols if c != "embedding"]


def orphan_checks() -> list[tuple[str, str]]:
    """(label, SQL) per edge table: count the rows whose source or destination
    key matches no node. Derived from EDGE_SPEC, so `validate` never names a
    table by hand."""
    checks = []
    for name, (_pk, _cols, (scol, stab), (dcol, dtab)) in EDGE_SPEC.items():
        spk, dpk = NODE_SPEC[stab][0], NODE_SPEC[dtab][0]
        label = f"{name} → {stab}" if stab == dtab else f"{name} → {stab}/{dtab}"
        checks.append((label,
                       f"SELECT COUNT(*) FROM {name} e "
                       f"WHERE NOT EXISTS (SELECT 1 FROM {stab} s WHERE s.{spk} = e.{scol}) "
                       f"OR NOT EXISTS (SELECT 1 FROM {dtab} d WHERE d.{dpk} = e.{dcol})"))
    return checks


def cross_repo_tables() -> list[str]:
    """Edge tables that carry source_repo/target_repo (the crossref layer)."""
    return [name for name, (_pk, cols, _src, _dst) in EDGE_SPEC.items()
            if {"source_repo", "target_repo"} <= {c for c, _t in cols}]


# ===================================================================
# Forgetting one repository (`python -m graph_generator forget`)
# ===================================================================


def _read_keys(database, sql: str, params: dict, types: dict) -> list:
    """First column of every row of one query, read in its own snapshot."""
    with database.snapshot() as snapshot:
        return [row[0] for row in snapshot.execute_sql(sql, params=params, param_types=types)]


def _clear_snapshot_marks(database, repo: str, printer) -> None:
    """The history layer's Commits rows that mark *repo* as their complete snapshot lose
    the mark (partitioned DML, idempotent)."""
    cleared = database.execute_partitioned_dml(
        "UPDATE Commits SET snapshot = '' WHERE snapshot = @repo",
        params={"repo": repo}, param_types={"repo": spanner.param_types.STRING})
    if cleared:
        printer(f"  Cleared the snapshot mark of {cleared:,} Commits rows.")


def forget_repo(database, repo: str, *, confirm: bool, printer=print,
                ask=input) -> dict[str, int]:
    """Delete one repository's rows: every node whose `repo` is *repo*, and every
    edge whose source or destination is one of those nodes (cross-repo edges too).

    1. Read the keys of each node table WHERE repo = @repo.
    2. Read the keys of each edge table whose source or destination key is among
       them (IN UNNEST(@keys), at most SPANNER_BATCH_SIZE keys per query).
    3. Print the counts. Without *confirm*, go on only when ask() returns "yes";
       any other answer, or EOFError from a closed stdin, prints "Aborted." and
       returns {}. A repository without rows has nothing to confirm.
    4. Clear the mark of every Commits row whose `snapshot` is *repo* (also when the
       repository had no rows). Consumed first, an interrupted delete leaves no
       partial snapshot still marked complete.
    5. Delete the edges, then the nodes, SPANNER_BATCH_SIZE keys per batch, so no
       step leaves an edge without its node. Spanner deletes are idempotent: a
       run that stops halfway is finished by running it again.

    Returns the deleted count of every table, edge tables first (all 0 when the
    repository has no rows). Every read and delete comes from NODE_SPEC / EDGE_SPEC.
    """
    string = spanner.param_types.STRING
    step = config.SPANNER_BATCH_SIZE
    node_keys = {table: _read_keys(database, f"SELECT {pk} FROM {table} WHERE repo = @repo",
                                   {"repo": repo}, {"repo": string})
                 for table, (pk, _cols) in NODE_SPEC.items()}
    plan: dict[str, list] = {}
    for table, (pk, _cols, (scol, stab), (dcol, dtab)) in EDGE_SPEC.items():
        ends = list(dict.fromkeys(node_keys[stab] + node_keys[dtab]))
        sql = f"SELECT {pk} FROM {table} WHERE {scol} IN UNNEST(@keys) OR {dcol} IN UNNEST(@keys)"
        found: dict = {}
        for i in range(0, len(ends), step):
            found.update(dict.fromkeys(_read_keys(
                database, sql, {"keys": ends[i:i + step]},
                {"keys": spanner.param_types.Array(string)})))
        plan[table] = list(found)
    plan.update(node_keys)

    total = sum(len(keys) for keys in plan.values())
    if not total:
        printer(f"  Repo {repo!r} has no rows: nothing to delete.")
        _clear_snapshot_marks(database, repo, printer)
        return dict.fromkeys(plan, 0)
    printer(f"  Rows of repo {repo!r}: its nodes and the edges that touch them")
    for table, keys in plan.items():
        if keys:
            printer(f"    {table:<25} {len(keys):>10,}")
    if not confirm:
        try:
            answer = ask("Type 'yes' to delete these rows: ")
        except EOFError:
            answer = None
        if answer != "yes":
            printer("Aborted.")
            return {}
    _clear_snapshot_marks(database, repo, printer)
    for table, keys in plan.items():
        for i in range(0, len(keys), step):
            with database.batch() as batch:
                batch.delete(table, spanner.KeySet(keys=[[key] for key in keys[i:i + step]]))
    printer(f"  Deleted {total:,} rows of repo {repo!r}.")
    return {table: len(keys) for table, keys in plan.items()}


def _columns_sql(cols: list[tuple[str, str]]) -> str:
    return ",\n        ".join(f"{name:<12} {_TYPE_SQL[t]}" for name, t in cols)


def node_table_ddl() -> list[str]:
    out = []
    for name, (pk, cols) in NODE_SPEC.items():
        out.append(f"CREATE TABLE {name} (\n        {_columns_sql(cols)}\n    ) "
                   f"PRIMARY KEY ({pk})")
    return out


def edge_table_ddl() -> list[str]:
    out = []
    for name, (pk, cols, _src, _dst) in EDGE_SPEC.items():
        out.append(f"CREATE TABLE {name} (\n        {_columns_sql(cols)}\n    ) "
                   f"PRIMARY KEY ({pk})")
    return out


def graph_ddl() -> str:
    node_list = ",\n    ".join(NODE_TABLES)
    edge_defs = []
    for name, (_pk, _cols, (scol, stab), (dcol, dtab)) in EDGE_SPEC.items():
        spk = NODE_SPEC[stab][0]
        dpk = NODE_SPEC[dtab][0]
        edge_defs.append(
            f"{name}\n"
            f"      SOURCE KEY ({scol}) REFERENCES {stab} ({spk})\n"
            f"      DESTINATION KEY ({dcol}) REFERENCES {dtab} ({dpk})")
    edge_list = ",\n    ".join(edge_defs)
    return (f"CREATE OR REPLACE PROPERTY GRAPH {config.GRAPH_NAME}\n"
            f"  NODE TABLES (\n    {node_list}\n  )\n"
            f"  EDGE TABLES (\n    {edge_list}\n  )")


def model_ddl(project: str) -> str:
    """The remote model HistoryEmbedding: Vertex AI's config.HISTORY_EMBED_MODEL at
    config.EMBED_LOCATION in *project*. Spanner calls it through ML.PREDICT, as its service
    agent, for the history layer's writes and for readers' query text alike."""
    return f"""CREATE OR REPLACE MODEL {HISTORY_MODEL}
INPUT (content STRING(MAX), task_type STRING(MAX))
OUTPUT (embeddings STRUCT<statistics STRUCT<truncated BOOL, token_count FLOAT64>, values ARRAY<FLOAT64>>)
REMOTE OPTIONS (endpoint = '//aiplatform.googleapis.com/projects/{project}/locations/{config.EMBED_LOCATION}/publishers/google/models/{config.HISTORY_EMBED_MODEL}')"""


def _all_table_ddl() -> list[str]:
    return node_table_ddl() + edge_table_ddl()


# ===================================================================
# Instance / database lifecycle
# ===================================================================


def create_instance(project_id: str | None, instance_id: str, region: str):
    """Create Spanner Enterprise instance with 100 PU. Without a project the
    client library's default (ADC / gcloud) names the resources."""
    from google.cloud.spanner_admin_instance_v1.types import spanner_instance_admin

    client = spanner.Client(project=project_id, disable_builtin_metrics=True)
    project_id = project_id or client.project

    instance = client.instance(instance_id)
    if instance.exists():
        print(f"  Instance '{instance_id}' already exists, skipping.")
        return

    config_name = f"projects/{project_id}/instanceConfigs/regional-{region}"
    admin_api = client.instance_admin_api
    instance_proto = spanner_instance_admin.Instance(
        name=f"projects/{project_id}/instances/{instance_id}",
        config=config_name,
        display_name="CodeDoc Graph RAG",
        processing_units=100,
        edition=spanner_instance_admin.Instance.Edition.ENTERPRISE,
    )

    print(f"  Creating instance '{instance_id}' (Enterprise, 100 PU, {region})...")
    operation = admin_api.create_instance(
        parent=f"projects/{project_id}",
        instance_id=instance_id,
        instance=instance_proto,
    )
    print("  Waiting for instance creation...")
    operation.result(timeout=300)
    print(f"  Instance '{instance_id}' created (Enterprise edition).")


def create_database(project_id: str, instance_id: str, database_id: str):
    """Create the database, or migrate an existing one to the current schema; then add the
    property graph and the model HistoryEmbedding, whose endpoint names *project_id*, else the
    client's ADC project."""
    client = spanner.Client(project=project_id, disable_builtin_metrics=True)
    instance = client.instance(instance_id)
    project_id = project_id or client.project

    database = instance.database(database_id)
    if database.exists():
        print(f"  Database '{database_id}' already exists — migrating schema...")
        migrate_schema(database)
        _add_graphs(database)
        _add_model(database, project_id)
        return

    table_ddl = _all_table_ddl()
    print(f"  Creating database '{database_id}' with {len(table_ddl)} tables...")
    database = instance.database(database_id, ddl_statements=table_ddl)
    operation = database.create()
    print("  Waiting for database creation...")
    operation.result(timeout=600)
    print(f"  Database '{database_id}' created with {len(table_ddl)} tables.")

    _add_graphs(database)
    _add_model(database, project_id)


def _existing_tables(database) -> set[str]:
    with database.snapshot() as snapshot:
        rows = snapshot.execute_sql(
            "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = ''")
        return {r[0] for r in rows}


def _existing_columns(database, table: str) -> set[str]:
    with database.snapshot() as snapshot:
        rows = snapshot.execute_sql(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = '' AND TABLE_NAME = @t",
            params={"t": table}, param_types={"t": spanner.param_types.STRING})
        return {r[0] for r in rows}


def migrate_schema(database):
    """Idempotently add missing tables and columns to an existing database.

    Reads INFORMATION_SCHEMA and issues only the deltas (CREATE TABLE for new
    tables, ALTER TABLE ADD COLUMN for new columns) so upgrading a graph built
    by an older version never drops data. The property graph and model are
    refreshed separately via CREATE OR REPLACE.
    """
    existing = _existing_tables(database)
    ddl: list[str] = []

    # New tables
    all_specs = {**{n: NODE_SPEC[n][1] for n in NODE_SPEC},
                 **{n: EDGE_SPEC[n][1] for n in EDGE_SPEC}}
    create_map = {name: stmt for name, stmt in
                  zip(list(NODE_SPEC) + list(EDGE_SPEC), _all_table_ddl())}
    for name in list(NODE_SPEC) + list(EDGE_SPEC):
        if name not in existing:
            ddl.append(create_map[name])

    # New columns on existing tables
    for name, cols in all_specs.items():
        if name not in existing:
            continue
        have = _existing_columns(database, name)
        for col, typ in cols:
            if col not in have:
                ddl.append(f"ALTER TABLE {name} ADD COLUMN {col} {_TYPE_SQL[typ]}")

    if not ddl:
        print("  Schema already up to date — no table/column changes.")
        return
    print(f"  Applying {len(ddl)} schema change(s):")
    for stmt in ddl:
        print(f"    {stmt.splitlines()[0].strip()[:80]}")
    operation = database.update_ddl(ddl)
    operation.result(timeout=600)
    print("  Schema migration complete.")


def _add_graphs(database):
    """Add / refresh the property graph definition."""
    try:
        print("  Adding property graph definition...")
        operation = database.update_ddl([graph_ddl()])
        print("  Waiting for graph creation...")
        operation.result(timeout=300)
        print(f"  Property graph created: {config.GRAPH_NAME}")
    except gax_exceptions.GoogleAPICallError as e:
        print(f"  Graph creation note: {e}")


def _add_model(database, project: str):
    """Add / refresh the HistoryEmbedding model, after the property graph."""
    try:
        print("  Adding HistoryEmbedding model...")
        operation = database.update_ddl([model_ddl(project)])
        print("  Waiting for model creation...")
        operation.result(timeout=300)
        print(f"  Model created: {HISTORY_MODEL}")
    except gax_exceptions.GoogleAPICallError as e:
        print(f"  Model creation note: {e}")


def destroy_all(project_id: str, instance_id: str, database_id: str):
    """Drop database and delete instance."""
    client = spanner.Client(project=project_id, disable_builtin_metrics=True)
    instance = client.instance(instance_id)

    database = instance.database(database_id)
    if database.exists():
        print(f"  Dropping database '{database_id}'...")
        database.drop()
        print("  Database dropped.")

    if instance.exists():
        print(f"  Deleting instance '{instance_id}'...")
        instance.delete()
        print("  Instance deleted.")


def verify(project_id: str, instance_id: str, database_id: str):
    """Verify tables, graphs and models exist."""
    client = spanner.Client(project=project_id, disable_builtin_metrics=True)
    instance = client.instance(instance_id)
    database = instance.database(database_id)

    with database.snapshot() as snapshot:
        results = snapshot.execute_sql(
            "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA = '' ORDER BY TABLE_NAME"
        )
        tables = [row[0] for row in results]
        print(f"  Tables ({len(tables)}): {', '.join(tables)}")
        expected = set(NODE_TABLES) | set(EDGE_TABLES)
        missing = expected - set(tables)
        if missing:
            print(f"  MISSING tables: {', '.join(sorted(missing))}")

    with database.snapshot() as snapshot:
        try:
            results = snapshot.execute_sql(
                "SELECT PROPERTY_GRAPH_NAME FROM INFORMATION_SCHEMA.PROPERTY_GRAPHS"
            )
            graphs = [row[0] for row in results]
            print(f"  Property graphs ({len(graphs)}): {', '.join(graphs)}")
        except Exception as e:
            print(f"  Property graphs: none yet ({e})")

    with database.snapshot() as snapshot:
        try:
            results = snapshot.execute_sql(
                "SELECT MODEL_NAME FROM INFORMATION_SCHEMA.MODELS"
            )
            models = [row[0] for row in results]
            if models:
                print(f"  Models ({len(models)}): {', '.join(models)}")
            else:
                print("  Models: none yet (run python -m graph_generator setup spanner "
                      "--skip-instance to create HistoryEmbedding)")
        except Exception as e:
            print(f"  Models: none yet ({e})")


def main():
    parser = argparse.ArgumentParser(
        prog="python -m graph_generator.setup_spanner_graph",
        description="Setup Spanner Graph for CodeDoc",
    )
    parser.add_argument("--project", default=PROJECT_ID, help="GCP project ID")
    parser.add_argument("--region", default=REGION, help="Spanner region")
    parser.add_argument("--instance", default=INSTANCE_ID, help="Spanner instance ID")
    parser.add_argument("--database", default=DATABASE_ID, help="Spanner database ID")
    parser.add_argument("--skip-instance", action="store_true", help="Skip instance creation")
    parser.add_argument("--migrate", action="store_true",
                        help="Only add missing tables/columns to an existing database, then "
                             "refresh the property graph and the model")
    parser.add_argument("--destroy", action="store_true", help="Tear down all resources")
    parser.add_argument("--verify", action="store_true", help="Verify setup")
    args = parser.parse_args()

    print(f"Project: {args.project}")
    print(f"Instance: {args.instance}")
    print(f"Database: {args.database}")
    print(f"Region: {args.region}")
    print()

    if args.destroy:
        print("DESTROYING all resources...")
        confirm = input("Type 'yes' to confirm: ")
        if confirm != "yes":
            print("Aborted.")
            return
        destroy_all(args.project, args.instance, args.database)
        return

    if args.verify:
        print("Verifying setup...")
        verify(args.project, args.instance, args.database)
        return

    if args.migrate:
        print("Migrating existing database schema...")
        client = spanner.Client(project=args.project, disable_builtin_metrics=True)
        database = client.instance(args.instance).database(args.database)
        migrate_schema(database)
        _add_graphs(database)
        _add_model(database, args.project or client.project)
        return

    if not args.skip_instance:
        print("Step 1: Creating Spanner instance...")
        create_instance(args.project, args.instance, args.region)
    else:
        print("Step 1: Skipping instance creation (--skip-instance)")

    print("\nStep 2: Creating database with tables and graphs...")
    create_database(args.project, args.instance, args.database)

    print("\nStep 3: Verifying setup...")
    verify(args.project, args.instance, args.database)

    print("\nDone! Spanner Graph infrastructure is ready.")
    print(f"  Instance: {args.instance}")
    print(f"  Database: {args.database}")
    print(f"  Graph: {config.GRAPH_NAME}")


if __name__ == "__main__":
    main()
